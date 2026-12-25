# Zendesk

Status: current.

If your customer answers live as articles in a Zendesk help centre, this page shows how to keep a knowledge base
current with the categories you pick, so an agent answers from the article as it reads today and cites it, instead of
quoting an old export.

## Connect Zendesk

<!-- site: steps -->
1. **Turn on the app.** A team admin opens **Data Gateway › Connected apps**, finds Zendesk and presses **Turn on**.
   On the app's **Auth configs** tab, press **New auth config** and copy the **Callback URL**.
2. **Make an OAuth client in Zendesk.** A Zendesk admin adds an OAuth client in the Admin Center with that callback
   URL as its redirect address. Back in Ops AI, enter the account's address, such as
   `https://yourcompany.zendesk.com`, and the client's identifier and secret.
3. **Sign in the team login.** Use a Zendesk account that can read the help centre. Zendesk asks it to allow reading
   help centre articles, and nothing else.
4. **Add a source.** In **Knowledge bases**, open a knowledge base, press **Add data source**, choose **From your
   apps**, pick Zendesk and search for the categories to take in. Tick **Attachments** to take in each article's
   attachments too.
5. **Sync.** Press **Create and sync**.

You can add the same source from the command line:

```bash
opsai kb scopes --plugin opsai.zendesk --source help_center --query "Loan"
opsai kb add-source "Help centre" --kb kb_... --plugin opsai.zendesk --source help_center --value categories=<category id>
opsai kb sync kb_...
```

## Check indexing

The **Documents** tab lists the categories' articles as indexed, one per language you asked for, and the knowledge
base's **Test** panel answers a question from them with the article cited. A later sync fetches only the articles
edited since the last one. Once a day a sync lists the whole help centre, and an article that was archived or deleted
in Zendesk leaves the knowledge base then.

## Articles and tools

| Kind | What |
|---|---|
| Knowledge source | The current articles of the categories and languages you pick, and their attachments when you ask for them |
| Read tools | List articles, read one article or attachment, list the articles changed since the last sync, and find categories |

## Source options

| Option | What it does | Default |
|---|---|---|
| Categories | The categories to take in | Every category |
| Languages | The language codes to take in, such as `en-us` | The help centre's default language |
| Attachments | Also takes in each article's attachments | Off |
| Schedule | When the source syncs | Daily at 03:00 |

## Sign-in

Zendesk signs in with OAuth through your own OAuth client, and asks for one permission: read help centre articles.
API tokens are not offered. Ops AI keeps the client secret and the sign-in sealed, never shows them again, and uses
them only for your team. See [Sign in with OAuth](sign-in-oauth.md).

| What you see | What to do |
|---|---|
| Access was not given in Zendesk | Connect again and allow the permission |
| The client secret is wrong, or its client is not in this Zendesk account | Replace the secret on the app's **Auth configs** tab, then reconnect |
| A sync fails and the source waits for a reconnect | The sign-in ended in Zendesk. Sign the team login in again; the answers the base already had stay until then |

## Not covered

- The app is read-only. Ops AI never edits an article.
- An article limited to a user segment, such as staff only, is left out, so a knowledge base never answers from an
  article that not every reader of the help centre may see.
- The app has one team login. Pick only categories that the whole team may read.
- Brands and labels cannot be picked yet.
- The app has run against a stand-in help centre only. A sync of a real Zendesk account is **unverified**.

## Next

<!-- site: cards -->
- [Answer questions from your documents](../use-cases/answer-from-documents.md): The knowledge base from start to finish.
- [Confluence](confluence.md): The same for wiki spaces.
