# A new team's assistant answers from its knowledge and files

Status: passing. Id: `uc-619`. Service: `agents-service`. Layers: api.

A team made after install gets its built-in apps (Knowledge, Files, Document types, Mailboxes) and its Ops Assistant
from the `team.created` event, with no dev seed. Its assistant then answers from the team's knowledge and files, and
invites a person for an admin who asks.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A workspace admin makes a team, and before anyone opens it the team has its built-in apps and its Ops Assistant | api | 1, 2 | 2 |
| S2 | A person of the team asks the assistant a question, and it answers from the team's knowledge base | api | 3, 4 | 4 |
| S3 | The assistant reads a file the team uploaded | api | 5 | 5 |
| S4 | A team admin asks the assistant to invite a person, says yes on the card, and the person is on the Access page as invited with that role | api | 6, 7, 9 | 7 |
| S5 | Nobody invites through the assistant who may not invite on the Access page: a viewer, an admin who lost the role before the yes, an API key | api | 10, 11, 12 | 10 |
| S6 | The assistant's answer names the role and who was invited; an invite's link is in no chat, call log or model request | api | 8 | 8 |
| S7 | Inviting a person twice from chat leaves the link they have working | api | 13 | 13 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| Its own platform, tools, agents (scripted model), kb, files and documents services on a fresh database | the script starts them |
| For steps 6 to 13, platform, tools and agents again with platform-service's sign-in on (`OPS_AUTH_MODE=platform`), so each service checks the others' tokens as an install does | the script starts them |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Wanjiru (workspace admin) makes the Claims desk team, with Priya as its admin | 201 |
| 2 | Read the team's Apps cards and default chat agent, without opening the team first | four built-in cards; the default is the team's Ops Assistant (`ag_ops_` and a digest of tenant and team) |
| 3 | A person of the team makes a knowledge base, uploads a chargeback rule and syncs it; uploads a handover note to Files | the source indexes the rule |
| 4 | Start a chat with no agent named; ask the assistant to call `search_knowledge` | the thread's agent is that default; the call returns the rule through the gateway |
| 5 | Ask it to call `read_file` on the handover note | the call returns the note's text |
| 6 | Wanjiru makes the Loans desk team with Priya as its admin; Priya asks its assistant to invite a person as Reviewer | a card waits for her yes; the person is not in the member list |
| 7 | Priya answers Allow | the call succeeded; the member list shows the person as invited, with the role Reviewer (stored as `approver`) |
| 8 | Read the call's answer, every table of the services, and what the model was sent | the answer holds the role, who was invited (a member id, by which an admin finds the address on the Access page, beside a masked email) and who was not; the tables of the call log, the run and the chat hold that answer; no table and no model request holds a link |
| 9 | Read the team's audit log | one `member.invite` entry, and it names Priya |
| 10 | A viewer of the team asks for the same; Priya tries to answer the card, then the viewer answers Allow | Priya is refused `not_the_asker`; the call is refused `admin_required` with "Your role cannot invite people to this team; an Admin can."; the person is not in the member list |
| 11 | A second admin asks; Priya makes them a viewer; they answer Allow | refused `admin_required`; the person is not in the member list |
| 12 | With an API key that reads the team's tools: open a chat with the assistant, call the tool, call the Access page's invite | 401 or 403 each time; the person is not in the member list |
| 13 | Priya invites a person on the Access page, then asks the assistant to invite the same person and answers Allow; the person opens their link | the answer names them as not invited, with the reason "was invited before and hasn't joined yet", and says that a link is made on the Access page, where their role is chosen again; the link lets them in |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-619-api.py` | passing |

## Non-vacuous check

Step 2 fails when platform-service's relay cannot reach tools and agents (both URLs pointed at a closed port): no
built-in cards and no default agent, `([], '')`. Step 4 failed when tools-service started without its knowledge
search wired in ("This tools-service searches no knowledge").
