# Demo mailbox on Fly

Status: current. A mail server for demos: `notices@<mail-domain>`, which the platform reads and answers from, and
`clerk@<mail-domain>`, which sends the notice and gets the answers. Mail between the two never leaves the server, so the
demo runs from email to email with no outside provider. Proven with Stalwart v0.16.27 as a local program
([court order demo](../console/mailbox-demo.md)); the second mailbox on Fly is **unverified**.

## What runs where

| Part | Where | Notes |
|---|---|---|
| Mail server | Fly app `<app-prefix>-mail` (your Fly org, one region), one shared-cpu-1x machine with 512 MB, always on | Stalwart Mail Server v0.16.27; SMTP in on 25, SMTP over TLS on 465, IMAP over TLS on 993, ACME on 443 |
| Address | A dedicated IPv4 and IPv6 address, allocated with `fly ips allocate-v4` and `fly ips allocate-v6` | Plain SMTP has no SNI, so a shared Fly IPv4 cannot route it |
| Data | Volume `mail_data` (1 GB) at `/data`: `/data/etc/config.json` and the RocksDB store in `/data/db` | |
| TLS | Let's Encrypt certificate for `mx.<mail-domain>`, obtained and renewed by Stalwart (TLS-ALPN-01 on 443) | |
| DNS | Your DNS provider, zone `<mail-domain>` | Add only the records below |

| Record | Type | Value |
|---|---|---|
| `<mail-domain>` | MX | `10 mx.<mail-domain>` |
| `<mail-domain>` | TXT | `v=spf1 -all` (nothing outside is sent as this domain) |
| `mx.<mail-domain>` | A | `<dedicated IPv4>` |
| `mx.<mail-domain>` | AAAA | `<dedicated IPv6>` |

Fly forwards each port as raw TCP with the PROXY protocol (v2), so Stalwart sees the sender's real address; the
public listeners trust the header only from Fly's proxy networks (`172.16.0.0/12`, `fdaa::/16`).

## What the demo needs of the server

| Setting | Value | Why |
|---|---|---|
| Accounts | `notices@<mail-domain>` and `clerk@<mail-domain>`, a password each | One is read and answers; the other sends and is answered |
| Listener on 465 | TLS from the first byte, sign-in allowed | Both sides send through it. The platform reads 465 as TLS from the first byte and any other port as STARTTLS |
| Listener on 993 | IMAP, TLS from the first byte | Both inboxes are read there |
| Outbound routing | The default: a recipient in a domain of the server goes to the `local` route | Delivery to the other mailbox needs no port 25, which Fly blocks |
| Rate limit "Sender address to recipient throttle" | 250 an hour, up from 25: `stalwart-cli query MtaInboundThrottle` names its id, then `stalwart-cli update MtaInboundThrottle <id> --field rate/count=250`, then restart the server: it reads the limit when it starts | Each notice brings four messages to one inbox, so the seventh run within an hour is refused (`452 4.4.5 Rate limit exceeded`) and the walk fails at "reply" |
| Spam filter | Off | Every message lands in INBOX, the one folder read |

A signed-in account may send only from its own address: another From is refused with
`501 5.5.4 You are not allowed to send from this address`.

## Secrets

| Value | Kept in |
|---|---|
| Both mailbox passwords | `staging-demo-mail.env` in the staging config folder on the maintainer's machine (mode 600), as `OPS_DEMO_MAILBOX_PASSWORD` and `OPS_DEMO_SENDER_PASSWORD`. The setup stores the first as the demo team's secret `LEGAL_ORDERS_MAILBOX_PASSWORD`; the second is never stored in the platform |
| Stalwart admin password | Fly secret `STALWART_RECOVERY_ADMIN` on `<app-prefix>-mail`, and a private env file (mode 600) |

The deploy files (`Dockerfile`, `entrypoint.sh`, `fly.toml`, `configure.py`) are in a private deploy directory. The image
is the stock Stalwart image with an entrypoint that hands the root-owned Fly volume to the `stalwart` user and starts the
server with `--config /data/etc/config.json`.

`make court-order-demo ENV=staging MODE=mail` allows `mx.<mail-domain>` on the egress list, connects the mailbox and
proves both directions.

## Admin and passwords

The admin API listens only on the private network: `fly proxy 18081:8080 -a <app-prefix>-mail`, then the
`stalwart-cli` (github.com/stalwartlabs/cli) with `STALWART_URL=http://127.0.0.1:18081`.

| To | Do |
|---|---|
| Make the sender's mailbox | `stalwart-cli create Account/User --file <file>`, the file holding `name`, `domainId` (from `stalwart-cli query Domain`) and `credentials`; delete the file afterwards |
| Change a password | Write a new value into the private file (`openssl rand -base64 33 \| tr -d '/+=' \| cut -c1-32`), set it on the server, then run `make court-order-demo ENV=staging SETUP_ONLY=1`: it replaces the stored secret once the server refuses the old one |
| Remove a mailbox | `stalwart-cli delete Account/User <id>` |

## Cost

Fly list prices: shared-cpu-1x with 512 MB about 3.19 USD a month, the dedicated IPv4 2.00 USD, the 1 GB volume
0.15 USD: about 5.35 USD a month. The machine never stops, since mail servers retry but do not wait for a cold start.
Unverified against an invoice.

## Not covered

| Item | State |
|---|---|
| Answers to addresses outside `<mail-domain>` | Not possible from Fly (outbound 25 blocked), and SPF refuses the domain elsewhere |
| Backups | None; the mailboxes hold demo mail only |
| Certificate renewal | Scheduled by Stalwart ahead of expiry. An ACME task left pending across a restart did not run once; setting the domain's certificate management to Manual and back to Automatic (`stalwart-cli update Domain <id>`) queued a fresh order, which succeeded |
| `Proxy protocol error: end of stream` in the logs every 30 s | Fly's TCP health check on 25 connects without a PROXY header; harmless |
