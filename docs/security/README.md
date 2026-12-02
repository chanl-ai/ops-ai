# Security

Status: current. Each page is checked against the code of this release.

These pages are for a security or risk reviewer who is judging Ops AI for a regulated team. Each page states the
behaviour, the default, how an admin changes it and the limits. Unless a page says otherwise, it applies to a self-hosted
install and a hosted one alike.

## In short

- Every team's data is closed to every other team, and every organisation's data is closed to every other organisation.
- People sign in through your identity provider over OIDC or SAML. A first sign-in never makes anyone an admin.
- Agents and workflows draft changes to your systems. Each team decides which of those changes wait for a person. Every change sent over MCP waits, except a call that only creates a draft.
- People see personal data masked by default. The model sees the real values, and only a model cleared for the data may serve a call.
- Every model call goes through one AI gateway in the install, with a key, a budget and no prompt text in its log.
- Tools reach only the HTTPS hosts a Security admin allows, and agents hold no credentials.
- A crash does not send a write twice. A replacement process continues from the last recorded step.
- Nothing in the platform calls home.

## Topics

<!-- site: cards -->
| Topic | What it answers |
|---|---|
| [Tenancy and isolation](tenancy-and-isolation.md) | How teams and organisations are kept apart, in the services and in the database |
| [Identity and sign-in](identity-and-sign-in.md) | OIDC and SAML single sign-on, group rules, passwords, sessions and step-up |
| [Access, approvals and audit](access-approvals-and-audit.md) | Roles, which writes wait for a person, and what is recorded |
| [Data handling and masking](data-handling-and-masking.md) | What people see masked, where data is stored and how long it is kept |
| [Model calls](model-calls.md) | Which model sees what, under which key, budget and clearance |
| [Egress and connections](egress-and-connections.md) | Where a tool call may go, and how it signs in to your systems |
| [Recovery and redrive](recovery-and-redrive.md) | What a crash repeats and what it never does, and who may send a stopped run on |

## Next

<!-- site: cards -->
- **[What's built today](../guide/whats-built-today.md)**: What is built and what is planned in this release.
- **[Security scanning](../deploy/security-scanning.md)**: The checks each release passes and how to verify a signed release.
