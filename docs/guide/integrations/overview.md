# Integrations

Status: current.

If your agents and workflows need other systems, such as a card ledger for a card dispute, Salesforce for a service case
or SharePoint and Confluence for a policy question, Ops AI brings each system in as an app. Once a team admin turns the
app on and someone signs in, its tools and knowledge become available to the team's agents. Every call goes through the
gateway, which holds the sign-in so that agents never have to, so nobody can lose track of who used which credential and
a single leaked key does not open every system.

## Apps that ship

<!-- site: cards -->
| App | What it brings | Sign-in |
|---|---|---|
| [Salesforce](salesforce.md) | Cases, accounts and contacts to read and change, Knowledge articles, and a case helper agent | OAuth, team or each person |
| [GitHub](github.md) | Issues to read and comment on, and an issue helper agent | OAuth, team or each person |
| [SharePoint and OneDrive](sharepoint.md) | Files in document libraries, kept current in a knowledge base | OAuth, team |
| [Amazon S3](s3.md) | Files in S3 buckets or any S3-compatible store, in a knowledge base or a watched folder | Access key, team |
| [Confluence](confluence.md) | Pages of the spaces you pick, kept current in a knowledge base | Key or token, team |
| [Zendesk](zendesk.md) | Help centre articles of the categories you pick, kept current in a knowledge base | OAuth, team |
| [Website](website.md) | Pages of a website, kept current from its sitemaps and links | None |

Two more packs ship with every install, and neither needs a sign-in. One holds the case and task types a team starts from, such as complaints, account holds, document checks and write approvals. The other holds starter skills for drafting, reviewing, planning and research.

To try it now, open **Data Gateway › Connected apps** and turn on Website, which needs no sign-in.

You can also bring in any other REST API as an app. Press **Add custom app** on **Data Gateway › Connected apps** and [build a
tool](../build-your-first-tool.md) on it, or [build a plugin](build-a-plugin.md) to share it across teams.

## App sign-in

Each app accepts one or more kinds of sign-in. Choose the page that matches what the system's API asks for.

<!-- site: decision caption="Which sign-in an app needs, by what the system's API asks for" -->
- **What does the API ask for?**
  - **A person signs in on its own page, or a service API issues tokens to an app**: [Sign in with OAuth](sign-in-oauth.md).
  - **A static secret: an API key, a username and password, or a bearer token**: [Sign in with a key or password](sign-in-keys.md).
  - **Your policy forbids shared secrets, or the API requires mutual TLS**: [Sign in with a certificate](sign-in-certificates.md).

## Rules for every app

- A team admin turns an app on for each team. Installing an app offers it to every team, but it works for a team only
  after that team's admin turns it on.
- Agents and workflows hold no credentials. The gateway adds the account's sign-in to each call, checks that the host is
  allowed, and logs the call with who it ran as.
- By default, a tool that changes data runs as soon as an agent calls it. A team admin can make those changes wait for a person to approve them, either for the whole team, for one app or for one tool. See [Hold a write for approval](../use-cases/approve-a-write.md).
- Test runs use a sandbox account and live runs never do, so a test cannot change real records.

## Next

<!-- site: cards -->
- [Connect an app and use it in an agent](../use-cases/connect-an-app.md)
- [Apps](../apps.md): States, accounts and auth configs in the console.
- [Build a plugin](build-a-plugin.md)
