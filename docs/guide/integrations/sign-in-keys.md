# Keys and passwords

Status: current.

If an internal or vendor API takes an API key, a username and password, or a long-lived token instead of an OAuth
sign-in, this page shows how to give Ops AI that secret. Ops AI keeps the secret sealed on the app's account and adds it
to each call, so a tool, an agent or a model never holds it. If a tool or agent held the secret itself, anyone who can
read its configuration could read the key, and rotating it would mean editing every place it was pasted.

<!-- site: before-after caption="A key pasted into each tool, and a key sealed on the app's account" -->
- **Key held by the tool**: Anyone who can read the agent's configuration can read the key.
  - Rotating it means editing every place it was pasted
- **Key sealed on the account**: Ops AI adds it to each call, so no tool, agent or model holds it.
  - One key serves every tool that calls the app
  - You change it in one place

## Add a key

<!-- site: steps -->
1. **Turn the app on** in **Data Gateway › Connected apps**, or press **Add custom app** for an API that the catalog does not list.
2. **Enter the key** in the app's Connect window. The window asks only for the fields that the kind of sign-in needs, and
   offers a choice under **How it signs in** when the app accepts more than one kind.
3. **Press Run test.** A wrong key fails here, showing the system's own error, such as 401 Unauthorized, before any agent uses it.

The app reads **Connected** once the test passes. The key is never shown again, and a later change sends only the part you
are replacing.

If you skip the test, a wrong key comes to light only when the first agent calls the app and the call fails.

## Key kinds

| Kind | You give | What Ops AI adds to each call |
|---|---|---|
| No sign-in | Nothing | Nothing. Public sources such as a website use this |
| API key | The key | The key, in the header or query parameter that the app names |
| Username and password (basic) | A username and a password | An `Authorization: Basic` header |
| Bearer token | A token | An `Authorization: Bearer` header |

Ops AI refuses to save a tool if you typed a key into its `Authorization`, `X-Api-Key` or `Cookie` header. Put keys on the app's account instead, so that one key serves every tool that calls the app and you change it in one place.

## Personal keys

On an app where each person signs in, the team gives the address and how the key is sent, and each person gives their own
key. A person adds it from the chat card that asks for it, or from **My connections**.

- Ops AI seals the key in that person's own account row and never returns it in an answer.
- When a call acts for someone who has no key yet, Ops AI asks them for it on the spot. A call that nobody started, such as a schedule,
  is refused, because there is no person to act as.
- A wrong key fails only that person's calls, and everyone else's keep working. **Disconnect** removes the key.

## Options

| Option | What it does | Default |
|---|---|---|
| Client certificate | Adds a TLS client certificate to every call, for APIs that also require mutual TLS | None. See [Sign in with a certificate](sign-in-certificates.md) |
| Sandbox account | A second account with a test key. Test runs use it, and live runs never do | None |

## Limits

- Ops AI does not rotate a vendor's key. Rotate it at the vendor, then enter the new one.
- An app lists which of these kinds it accepts. A custom app can switch kind with **Change sign-in** on its **Settings** tab,
  which clears its keys and tokens. A plugin's kind is fixed, so add a new account to use another.

## Next

<!-- site: cards -->
- [Build your first tool](../build-your-first-tool.md): A REST tool on an app with a bearer key.
- [Sign in with OAuth](sign-in-oauth.md)
- [Sign in with a certificate](sign-in-certificates.md)
