# Certificates

Status: current.

If an app registration has to prove itself with a certificate whose private key you control, or an API requires mutual
TLS, this page shows how to set up certificate sign-in. Banks often forbid shared client secrets, and a security team
would block an integration that offered only a client secret. Ops AI supports three certificate sign-ins and keeps the
key sealed, so no person, tool or model can read it back.

## Set up certificate sign-in

You need the certificate and its private key as PEM text, from your certificate authority or security team, and the matching
public certificate registered at the app.

<!-- site: steps -->
1. **Open the app's sign-in.** Turn the app on in **Data Gateway › Connected apps**, or open its **Auth configs** tab.
2. **Pick the certificate option** in the Connect window (see the table below), and paste the certificate and its private
   key in PEM format. The key must have no password.
3. **Save.** Ops AI will not save a signing key that does not match its signing certificate.
4. **Check the account.** The account's API record carries the certificate's SHA-256 thumbprint, its subject, its expiry and a flag for expiry within
   30 days. The console does not show these yet, and it never shows the key.

## Options

<!-- site: compare caption="The three certificate sign-ins, and what each one proves" -->
- **OAuth app with a certificate**: Under **More settings**, set **How the client is sent** to private_key_jwt.
  - **What it does**: Every token request, refresh and sign-in carries a client assertion signed by your key, in place of a client secret
  - **You give**: Client ID, signing certificate, signing key
  - **Typical use**: Microsoft Entra app registrations at banks
- **Signed service account**: JWT bearer. No person signs in.
  - **What it does**: Ops AI asks for a token with a JWT signed by your key, and signs a new one when it expires
  - **You give**: Client ID (the issuer) and signing key. Optionally the certificate, a subject, an audience, and whether scopes go in the form or the claim
  - **Typical use**: DocuSign (the integration key, with a user ID as subject) and Google service accounts
- **Client certificate**: Mutual TLS.
  - **What it does**: Presents your certificate on the TLS handshake of every call, together with any of the kinds above or a key
  - **You give**: Client certificate, client key, and optionally a trusted CA
  - **Typical use**: APIs on a private network that require mutual TLS

The signing pair and the TLS pair are kept apart, so a signing key is never offered on a TLS handshake.

## Check the certificate on the account

The account reads **Connected**. The API record shows the thumbprint and expiry of the certificate you pasted, and flags it 30
days before it expires. Once it expires, every call from that account stops until someone pastes a new pair, so
put the renewal date in the calendar of whoever owns the certificate.

## Failures

| Case | What happens |
|---|---|
| The signing certificate has expired | Ops AI refuses before any token request, with the message "the signing certificate expired on <date>". The account asks to be connected again |
| The app refuses the assertion, for example because of a different key or a replay | The sign-in fails and names the app's host and error. It is never retried with a secret |
| The TLS handshake is refused | The call fails as a TLS failure and names the host |

## Keys and renewals

- Keys are RSA (RS256) or P-256 (ES256). Any other key is refused.
- Ops AI does not renew certificates. Renew yours at your certificate authority, then paste the new pair. The 30-day warning serves as your reminder.

## Next

<!-- site: cards -->
- [Sign in with OAuth](sign-in-oauth.md): Team and personal sign-in, and your own OAuth app.
- [SharePoint and OneDrive](sharepoint.md): An Entra app that can use a certificate.
