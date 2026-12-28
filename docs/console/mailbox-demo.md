# The court order demo

Status: current. Walked by `make court-order-demo` on a local stack, uploaded and by email against Stalwart v0.16.27.
On staging the same command has not run since its last database reset (**unverified** there).

A court orders the bank to hold a customer's funds. The notice arrives by email or is uploaded; the platform reads the
people it names, opens a case for each, a person approves the hold, the bank places it, and the sender is answered.

## Showing it

| When | Do this | Say this |
|---|---|---|
| An hour before | `make court-order-demo ENV=staging MODE=mail`; every line says PASS. Open the links it prints and sign in | |
| 1 | Email `services/agents-service/tests/fixtures/mailbox/levy_notice.pdf` from the sender's mailbox | "A court sends an order. Nobody has touched it yet." |
| 2 | Workflows > Runs, the newest run | "Within a minute it is read, and the sender has a thank-you." |
| 3 | Cases | "Three people, three cases. One is not our customer, and the case says so." |
| 4 | Human Tasks, "Place the hold for Marcus Bell": Place the hold | "Code worked out the amount and the handbook backs it. A person decides." |
| 5 | The case again | "The hold is at the bank, with its number." |
| 6 | Human Tasks, "Tell the sender the hold has been applied?": Approve; then the sender's inbox | "Nothing leaves without a yes, and here is the answer." |
| A step fails | Run the command again: it repairs the setup, releases earlier holds and names the step that is broken. With no mail, leave out `MODE=mail` and show steps 2 to 5 | "The same order, uploaded by a clerk." |

Each notice places holds that stay at the bank. After the command has run with `MODE=mail`, two more notices fit before
Priya Natarajan's account is fully held; running the command again releases them all.

## The command

`make court-order-demo` sets the demo up, sends one notice and follows it. It restarts nothing.

| Variable | Default | Meaning |
|---|---|---|
| `MODE` | `upload` | `upload`: no email, so nobody is answered. `mail`: the notice is emailed and the answers are looked for in the sender's own inbox |
| `ENV` | the local stack | `staging`: your staging app, with the files of `~/.config/ops-ai` |
| `SETUP_ONLY=1` | | Set up and stop |
| `DECIDE=console` | | Wait up to 15 minutes at each Human Task for a person to decide it in the console |
| `LONG=1` | | The six-page notice, which is read in the background |

Setup prints one line per record: FOUND, MADE, FIXED, SKIP or FAIL. A second run ends with `nothing made: everything was
already there`.

| Record | How it is found | When it is missing or wrong |
|---|---|---|
| The team Harbor & Pine Operations | by its name | made |
| The second person, who approves what the admin publishes | the saved sign-in, tried once | invited again; a new address when the account has another password |
| Egress hosts (Gmail, Microsoft 365, the mailbox's servers, the bank stand-in) | by name | allowed |
| Bank module, code module, levy agent with its handbook, skill and guardrail | by name in the team | made, and published by the second person |
| Document type and workflows | ids that start with the team's name | made, and published by the second person |
| The mailbox and its secret | by its address | connected; moved when its servers changed; the secret replaced when the server refuses it and a password is given; read again when the platform had stopped reading it |

The walk then prints PASS, FAIL or SKIP for each step: notice sent, intake started, document read, bank lookup, case per
debtor, human task, bank hold, hold at the bank, reply. It stops at the first FAIL, and the exit status is the number
of failures. Every wait has a limit (`DEMO_WAIT_SECONDS`, 180). The hold is read from the bank, not from the run, and
the answers from the sender's INBOX, not from what the platform says it sent.

## By email

On a local stack with no settings, GreenMail holds the mailbox and Mailpit (<http://localhost:8025>) stands for the
sender's inbox. With real servers, put these in `.run/demo-mail.env`, or for staging in
`~/.config/ops-ai/staging-demo-mail.env` (mode 600). The environment wins over the file, and no value is printed.

| Name | Value |
|---|---|
| `OPS_DEMO_MAILBOX` | the team's mailbox, such as `notices@<mail-domain>` |
| `OPS_DEMO_IMAP`, `OPS_DEMO_REPLY_SMTP` | `mx.<mail-domain>:993` and `mx.<mail-domain>:465` |
| `OPS_DEMO_MAILBOX_PASSWORD` | its password; needed until the team's secret holds it |
| `OPS_DEMO_SENDER`, `OPS_DEMO_SENDER_PASSWORD` | the mailbox the notice is sent from, such as `clerk@<mail-domain>` |

The mail server and its two mailboxes: [demo mailbox](../deploy/demo-mailbox.md).

## Staging

The bank stand-in's address comes from `staging.env` and its keys from `staging-bank.env`. The second person's sign-in is
kept in `staging-demo-people.env`. `make stg-db-reset` runs the setup after its deploy; when that fails, the reset ends
red and prints the command that runs it again. With no mailbox settings the setup of staging makes everything else and
ends red, naming them. The bank stand-in suspends when idle and answers again on the next
request; a restart loses its holds. It is an app of its own that `make stg-deploy` does not touch: when the walk prints
`deploy it from this checkout`, run `fly deploy <dir> -c <dir>/deploy/fly/staging/bank.toml --local-only --ha=false`
([Fly](../deploy/fly.md)).

Document reads use the alias `extract`, or `default` when there is none, so one notice costs one real model call there.

## Your own mailbox

A mailbox stays in the team that connects it, and an address is connected once in a workspace.

| Provider | Before | Then |
|---|---|---|
| Gmail | 2-Step Verification on, then an app password (<https://myaccount.google.com/apppasswords>) | Set `OPS_DEMO_MAILBOX`, `OPS_DEMO_IMAP=imap.gmail.com:993`, `OPS_DEMO_REPLY_SMTP=smtp.gmail.com:587` and `OPS_DEMO_MAILBOX_PASSWORD`, and run `make court-order-demo ENV=staging SETUP_ONLY=1`; then email the notice from another account |
| Microsoft 365 | An app registration with the Microsoft Graph application permissions `Mail.Read` and `Mail.Send`, admin consent given, and a client secret. They reach every mailbox of the tenant unless an Exchange application access policy limits them | Data > Secrets: add the client secret for the team. Channels > Email > Connect a mailbox: Microsoft 365, your address, the tenant id, the client id and the secret, replies with Microsoft 365. Then run the command with `SETUP_ONLY=1` and no `OPS_DEMO_MAILBOX`: the intake is made on the mailbox the team has. Tested against a stand-in only (**unverified** on a real tenant) |

When nothing arrives, the Activity page filtered to the mailbox lists each email and why one was skipped; an email with
no attachment is skipped.

## One email, several kinds of order

One email with two restraining notices and a tax authority's order is read in one run per attachment. On a local stack:

1. From `services/agents-service`, run
   `uv run python scripts/send_levy_email.py --fixture ../documents-service/tests/fixtures/mail/mixed_levies.json --mailbox levies@harborpine.test --key-suffix run-2`.
   Change `run-2` for each send: the same email sent again is recorded as a duplicate and starts nothing.
2. Workflows > Runs shows one `levy_mail` run waiting to answer and three `levy_read_one` runs. Cases shows a case per
   order, and the bank stand-in's webhook page one `levy.processed` message per document.
3. Approve the reply on Human Tasks. Workflows > `levy_files` > Run with files handles uploaded files the same way.
