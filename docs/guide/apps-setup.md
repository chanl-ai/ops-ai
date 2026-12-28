# Set up an app

Status: current.

This page is for team admins. An agent can only use a system after you turn that system's app on and someone signs in to it, and while an app's card shows **Needs sign-in** or **Available**, any agent that depends on it fails or waits. The page shows you how to turn an app on, sign it in, bring your own OAuth app and turn the app off again. To learn what apps, tools and accounts are, see [Tools
and apps](apps.md).

## Get an app working

<!-- site: steps -->
1. **Turn the app on.** Press **Turn on** on its card and answer the questions the window asks.
2. **Sign in.** Press **Sign in the team login**, or let each person sign in from **My connections**.
3. **Check the state.** The card reads **Connected** once an account has signed in and its test has passed.
4. **Fix what the card names.** Every other state has one next action, listed below.

## App states

Every app card shows one state, both on the **Connected apps** page and at the top of the app's own page. The app's **Settings** tab shows the same state, and each state has one next action.

<!-- site: state caption="An app from installed to connected, and where it can fall back" -->
- **Available**: Installed and not on for the team
  - **Needs sign-in**: A team admin presses **Turn on**
- **Needs sign-in**: On, with no account signed in yet
  - **Connected**: Someone signs in and the test passes
  - **Signed in, test failed**: The sign-in worked and the test failed
- **Signed in, test failed**: The failure is shown to members
  - **Connected**: A team admin presses **Reconnect** and the test passes
- **Connected**: The app works for the team
  - **Available**: A team admin presses **Turn off**

| State (`appState` in the API) | When | What a team admin does | What a member sees |
|---|---|---|---|
| Connected (`connected`) | The app is on and its account has signed in | Nothing to do | Nothing to do |
| Signed in, test failed (`test_failed`) | The app is on, and the test after the sign-in failed | **Reconnect** | The failure |
| Needs sign-in (`needs_sign_in`) | The app is on, but the team's account, or your own account on an app where each person signs in, has not signed in | **Connect** | **Sign in** from **My connections** |
| Auth config needs fixing (`auth_config_broken`) | The app is on for the team, but the auth config its account signs in through is gone or has no client secret, and the team has no other | **Fix the auth config** by adding or repairing one and signing in again. **Turn off** stays in Settings | Ask an admin |
| Needs an auth config (`needs_auth_config`) | The app is off for the team, and it signs in through an auth config the team does not have | **Add an auth config**, which opens the new auth config for that app and signs nobody in | Ask an admin |
| Available (`off`) | The app is installed and not on for the team, either because it was never turned on or because it was turned off | **Turn on** | Ask an admin |
| Not installed (`not_installed`) | The system does not hold this app's plugin, and the team never had it on | Nothing. The person who runs Ops AI at your company installs apps | The same |
| No longer installed (`removed`) | The team had it on, and the system no longer holds its plugin | **Delete app** removes what it left | The same |

The API also returns `appGroup`, which says who has to act next. `on` means the app works. `needs_you` means you have to
sign in yourself, and `needs_admin` means someone who manages the team's apps has to act. `gone` means the app's plugin is
no longer installed. The app's page, the **Connected apps** page, **My connections** and the chat picker all read this one value, so they
always agree. On an app where each person signs in, the state you see is your own sign-in. Only people who may manage the team's
apps, which means admins by default, see an auth config's name and id.

> [!NOTE]
> `off` means the app is installed and not on for the team, and `not_installed` means the plugin itself is missing.
> Earlier versions answered `not_installed` for both, so code that matched it for an app that is off should now match
> `off`.

## Turn an app on

Turning an app on for the team and connecting an account are two separate actions. Turning it on saves the team's setting
and opens no sign-in. Connecting is its own button, and the admin who turned the app on does not have to press it.

| Step | What happens |
|---|---|
| 1. On **Connected apps › Team setup**, press **Turn on** on the app's card. The app's page has the same button | An app that asks for something, such as a key or a place to sign in, opens the Turn on window. An app that asks for nothing, such as Website or a template pack like Core, turns on at once with no window, and its card reads Connected |
| 2. For an app that asks where you sign in, such as Salesforce, pick the place: login.salesforce.com, test.salesforce.com, or your company's address (My Domain) typed as its host | The choice is saved on the app's auth config |
| 3. Pick who signs in: **Everyone uses the team's login** or **Each person signs in** | Ops AI asks this once, when the app is first turned on |
| 4. Keep **Give the team's assistant this app's read tools** ticked, or untick it. An app that only loads knowledge, such as Website, does not ask | The assistant gets the app's read tools when the app is saved |
| 5. Press **Turn on** | The team's setting is saved and no sign-in window opens. A message reads, for example, **Saved. Salesforce is on for** and your team's name, with how many read tools were added and where members connect their own accounts |
| 6. Optional: press **Sign in with my login**, or **Sign in the team login** when everyone uses the team's login | The app's own sign-in page opens. Allow access there, and the window names the account that signed in |

A template pack, such as Core or Starter skills, is not listed on **Connected apps**, because nobody connects an account to it. Open
its page to turn it on or off. The empty template list on a page such as **Skills** links to it, and **Turn off** there
opens the same window as for any app.

An app reads Connected only after an account has signed in or a test has passed, and saving settings does not count. This holds wherever you save an app's settings, whether that is its **Settings** tab, a new auth config or the Turn on window. Each of them saves your changes without starting a sign-in. A sign-in starts only from a button labelled Connect or Sign in, which means **Connect** on the app's page once the app is on, **Sign in** on an account's row, or **Connect** on **My connections**.

If a member opens an app from **My connections** that the team has not turned on, they see **Not set up for your team yet** and the admins to ask, and they stay on **My connections**. Only someone who may turn the app on is offered **Turn on**, which opens the
app's page.

After turning the app on, a team admin connects the team's accounts. You can press **Add account** even before the app has any account, and the first account you add becomes the default.

### Add a loading tool back

A tool that only loads knowledge, such as Website's page tools, comes with its app and is not listed on the app's page. If
your team took one out earlier, syncs, previews, pickers and watched folders still run with it while the app is on. A
workflow step that names it is refused when you publish the workflow and when it runs. Turning the app off and on does
not add the tool back.

Someone who manages the team's apps adds it from the command line, with the app's id and the tool's name:

```sh
opsai apps add-tool plugin:opsai.web web_list_pages
```

The same call in the API is `POST /v1/apps/{app_id}/tools` with `{"tools": ["web_list_pages"]}`.

### Turn on a plugin's app

An app that a plugin brings (see the [plugins guide](plugins.md)) needs two things before its card offers Connect, and its first Connect window asks for more than the steps above.

| Who | What | Where |
|---|---|---|
| Platform admin | Installs the plugin, either as its folder in the plugins folder or pinned in the image. It is then offered to every team. Settings that are fixed for every team come from the install config | The install's plugin settings ([plugins guide](plugins.md)) |
| Security admin | Lists hosts that the app's own manifest does not name, such as a website a person adds as a source, and adds a range for a host on a private network. When your workspace asks Security about new addresses, a custom app or MCP server on an unlisted host waits in **Human Tasks** until a Security admin approves it | **Settings › Govern › Security › Egress**, **Add host** and **Add range** |
| Team admin | Presses **Turn on** | The window shows the app's settings, such as its API address, who signs in, the OAuth app (Ops AI's, or your own with its client ID, secret and the return address to register) and its sign-in address. **Turn on** saves them and opens no sign-in. **Sign in with my login** or **Sign in the team login** afterwards opens the app's sign-in page |

To find the app's page, open its card on **Data Gateway › Connected apps**. You connect only once, because test runs and live runs both sign in with the account you connected. The exception is an app with a sandbox account, which test runs use instead.

## Accounts and sign-in kinds

This section is for developers who script the setup. The rules apply to every app, whether it ships with Ops AI or comes from a plugin ([Install a plugin](plugins-install.md)).

### Sign-in kinds

The first time a team admin turns an app on, one call to the tools service creates the team's account, whatever kind of sign-in the app uses.
The `kind` field picks one of the plugin's `connection.kinds` (the first when left out) and cannot change once the account exists (`kind_fixed`). `credentials`
holds the kind's own fields. A key is stored sealed and is never sent back in a response. If a later turn-on sends only one part, only that part is
replaced. Test connection reads the manifest's `health_check` for every kind.

| Kind | `credentials` | What the tools service adds to each call |
|---|---|---|
| `none` | Nothing | Nothing |
| `api_key` | `key` | The key, in the header or query parameter that `connection.api_key` names |
| `basic` | `username`, `password` | `Authorization: Basic` |
| `bearer` | `token` | `Authorization: Bearer` |
| `oauth2_client_credentials` | None, with `clientId` and `clientSecret` beside it, or the platform's app | A token from `token_url`, fetched and renewed by the tools service |
| `oauth2_auth_code` | None, with the OAuth app as above | The team's or each person's token after they sign in |
| Either OAuth kind, where the app proves itself with its certificate | `clientAuth: private_key_jwt`, `signingCertificate` and `signingKey`, with `clientId` beside it and no client secret | A token asked for with a client assertion signed by the key (RFC 7523), on every token request, refresh, sign-in and disconnect. Microsoft Entra apps at banks use this |
| `oauth2_jwt_bearer` (a signed service account) | `signingKey`, and optionally `signingCertificate`, `subject`, `audience` and `scopeIn` (`form` or `claim`). `clientId` is the issuer | A token whose grant is a JWT signed by the key, and signed again when it expires. DocuSign uses it (client id is the integration key, `subject` is the user id, `audience` is `account-d.docusign.com`), and so does Google (client id is the service account email, `scopeIn` is `claim`) |
| Any kind | `clientCertificate`, `clientKey` and `trustedCa` | The client certificate on the TLS handshake. A refused handshake fails with `TLS_FAILED` |

A wrong key, password or token fails Test connection with the system's 401, and a call with it fails with
`UPSTREAM_ERROR` 401. A wrong client secret fails the token fetch with `AUTH_FAILED` and marks the connection
`needs_reconnect`. A Python tool's answer is scrubbed of the connection's credential, as a data tool's is.

The signing key and certificate are their own pair, separate from the mTLS `clientCertificate` and `clientKey`, so the
signing key is never offered on a TLS handshake. Saving a key that does not belong to its certificate is refused, naming
both, even when only one half changes. Every read shows the certificate's SHA-256 thumbprint, subject and expiry, and
whether it expires within 30 days. It never shows the key. A certificate past its expiry is refused before any token
request, as `AUTH_FAILED` "the signing certificate expired on <date>", and marks a team connection `needs_reconnect`.
When the system refuses an assertion itself (another key, a replay), the result is `AUTH_FAILED` naming its host and
error, and it is never retried with a secret. RS256 (RSA keys) and ES256 (P-256 keys) are the supported algorithms, and
any other key is refused.

### Who signs in

A team that gives `clientId` and `clientSecret` signs in with its own OAuth app, and one that gives neither uses the
platform's. `signIn` is either `team` or `person`. With `team`, one team login is used for every call (the console shows
it as "Everyone uses the team's login"). With `person`, each person signs in with their own login, from the chat card or
My connections, and calls act as them. A plugin lists which of these it allows. The team login is never a backup for each
person: `person_or_team` and `teamBackup: true` are refused, and an account stored with them reads as `person`. One
team's app, connection or token never serves another team, and one person's token never serves anyone else.

When each person signs in to a connection that uses a key, password or token, each person gives their own. The team
gives the address and how the key is sent, but no key of its own. A person gives theirs with
`PUT /v1/me/accounts/{id}/credentials` and `{credentials: {key}}` (`{username, password}` for `basic`, `{token}` for
`bearer`), from the chat card that asks for it or from My accounts. It is sealed in their own row and never answered
back. `GET /v1/me/accounts?every=true` lists every account of the team that a person can connect, with `connected`, the
method and the fields to give. A call acting for a person who has no key is refused with `CONNECTION_NOT_LINKED`, naming
`authKind` and `personFields`, so the console asks for the key in place. A call with nobody behind it is refused with
reason `no_person`. A wrong key fails only that person's call and leaves everyone else's working, and Disconnect removes
it.

### Use several accounts of one app

A team can keep several named accounts of one app, such as two Salesforce orgs or two GitHub servers. Each account has a
name that no other account of the app in the team holds, ignoring case and spaces. If two requests add an account with the
same name at the same moment, only one account is made and the other request is refused with 409 `account_name_taken`.

| Who | Call | What it does |
|---|---|---|
| Whoever holds `connections.manage` | `POST /v1/apps/{app}/accounts` with `{name, settings, makeDefault}` | Adds a live account that signs in where its `settings` say, at its own sign-in address. `makeDefault` makes it the team's default. A test account cannot be the default |
| Any member | `POST /v1/me/accounts/{id}/another` with `{name, settings}` | Adds a second account of their own, signing in where `settings` say. It only works for apps that sign in with an account. With no body, it is named "<person>'s other account" and signs in where `{id}` does |
| Any caller | `GET /v1/apps/{app}/accounts?usable=1&name=…&mine=1` | Lists the accounts a call may name, each with an `identity`. `usable` keeps the team's live accounts (what a workflow step or an agent names), `mine` adds the caller's own, and `name` keeps only the account with that name |
| A run | `POST /v1/calls` with `runContext.accounts: {appId: name}` | Each app's call uses the account named for its app. `runContext.account` (one name) is still read |
| A builder | An `ops.action.tool` step's `accounts` parameter, or an agent's `accounts` (`PATCH /v1/agents/{id}`) | The step's or agent's choice for each app. Publishing checks each one with the tools service and refuses 422 `account_name_unknown`, though a draft may name an account that is not made yet |
| A person | `PUT /chat/threads/{id}/connectors` with `{off, accounts}` | The chat's choice for each app, kept on the chat. `GET` lists each app's accounts when it has two or more, and the `account` in use |
| Deleting | `DELETE /v1/apps/{app}/accounts/{id}` | Refused with 409 `account_in_use` while a workflow draft or published version, or an agent, names the account. The details give `published`, `drafts`, `workflows` and `agents`. It is refused with 503 when the agents service cannot answer the count |
| Before a rename | `GET /v1/workflows/definitions/account-uses?app=…&name=…` | Counts the drafts and published versions that name the account. A rename rewrites none of them, so a published version is refused at its next call until its next publish names the new name |

The agents service sends what was chosen and never picks or compares names itself. A step's choice takes priority over a
chat's, and a chat's over the agent's. A call run with the team login keeps only the step's choice. The model is told which
account is in use and where it points, on its apps line ("Salesforce: on · uses EU org (kestrel-eu.my.salesforce.test)").
That line is read from the account's `pointsAt`, so a person's email never reaches the prompt, and the model has no tool
input that changes the account.

The tools service picks the account for each call as follows:

| Case | Account used |
|---|---|
| The call names an account for its app | That account of the call's team. An unknown name is refused with 404 `ACCOUNT_NOT_FOUND` and never falls back to the default |
| It names one person's own account | Only when the call acts for that person. Otherwise it is refused with 403 `ACCOUNT_NOT_YOURS`, so a step or schedule never signs in as someone |
| A test run names a live account | The app's test account. With none, the call is refused with 409 `SANDBOX_REQUIRED` |
| It names none and acts for a person with their own sign-ins | Their default. With two or more and none chosen, the result is `ACCOUNT_CHOICE_NEEDED` |
| Otherwise | The team's default |
| The named account's team sign-in ended (expired, refused or revoked) | None. The call answers 200 with `AUTH_FAILED` in its output, and the details name the account (`connection`) and `connectedEvent`. A run waits on that event ("Sign in to EU org again to continue"), a chat draws the sign-in card, and an admin's new sign-in reports the event so the run goes on. No other account is tried |

If an account's sign-in changes from `team` to `person`, a call acting for a person signs in as that person. A call
acting for nobody, such as a schedule, is refused with `CONNECTION_NOT_LINKED` and reason `no_person`.

Every account row, in the app's Accounts list and the account pickers, carries an `identity` that tells accounts apart.
A plugin's `connection.identity` names the settings to show. With none declared, the row shows what the sign-in filled,
then the account's own sign-in address, and for a custom app its address, with who signed in last. A second account that
points at the same place carries `samePlaceAs` with the first's name, which is a warning only. Each team row also carries
`signIn` (whose login its calls use, `team` or `person`) and `peopleSignedIn` (how many people hold their own sign-in on
that account). A member's Accounts tab lists the team's accounts and counts their own sign-ins (`me.signIns`).

In the console, an account row's Settings dialog changes the name, who signs in and the auth config, and the star on the
row makes it the team default. "Each person signs in" shows the count against the team's members, and a rename or a
change of who signs in first shows how many drafts and published versions name the account. A first turn-on through
Ops AI's own app keeps the sign-in address it asked for as a default on the auth config, so a second account can enter a
different address. If a team's first turn-on fixed the address, the address stays fixed, and the team adds an auth config
that holds an address as a default for a second org.

## Auth configs and secrets

An auth config is the saved OAuth app, with its client ID and secret, that an app signs in through. The app's **Auth configs** tab lists them. Each one is either **Ops AI**, which Ops AI keeps, or your team's own app. To bring your own app, such as a Salesforce connected app or a GitHub OAuth app, follow these steps.

| Step | Where |
|---|---|
| 1. Copy the **Callback URL** that Ops AI shows | **New auth config**, **Edit**, and the auth config's row on the app's page |
| 2. Register it as the callback URL of your app at the system | Salesforce: the connected app's Callback URL. GitHub: the OAuth app's Authorization callback URL |
| 3. Enter the app's client ID and secret in Ops AI | **New auth config** or **Edit**. The secret is sealed, and only its last four characters are shown |

A Salesforce app needs the **Manage user data via APIs (api)** and **Perform requests at any time (refresh_token,
offline_access)** scopes. Without the second, people are signed out when the first token ends.

The callback URL is built from the address people open Ops AI at. If your OAuth app rejects it, ask whoever runs Ops AI to
check that address. Changing the client ID or the permissions makes everyone with an account on it sign in again.

**Data Gateway › Secrets** lists the values that tools send, such as an API key in a header. Ops AI encrypts each value, never shows it again, and strips it from every response an app returns. A team's builders and admins add, change and delete that team's own secrets. A builder cannot see or change another
team's secrets, and reviewers, viewers and chat users cannot add any. If your workspace turns on **Only Security adds
secrets** under **Governance › Policies**, only the Security team adds them.

## A run waiting for a person

When a workflow acts for a person who has not yet signed in to an app where each person signs in, the run waits instead
of failing. **Human Tasks** shows a task called **Sign in to <App> to continue**.

- The person the run waits for presses **Sign in to <App>**. Once they have signed in, the run goes on by itself. They are
  never asked to choose between their own login and the team's, because that is the app's setting.
- Where the app has a team login, someone else who is allowed to run as it (team admins by default) can press **Run with
  the team login**, and the step goes on with it.

## Turn an app off

On the app's **Settings** tab, **Turn off** stops the app's tools for your team. Before anything stops, a window lists every agent and workflow that uses the app's tools; for an app that only loads knowledge it lists workflows, since no agent gets its tools. The app's accounts and the resources you added stay in place. The app then reads **Available** in its header and its Settings, and pressing **Turn on** there restores it as it was, with no window and no sign-in.

## Next

<!-- site: cards -->
- **[Tools and apps](apps.md)**: Apps, tools, accounts and approvals.
- **[Install and turn on a plugin](plugins-install.md)**: Add an app that the catalog does not have yet.
- **[Human tasks and approvals](human-tasks.md)**: Make an app's writes wait for a person.
