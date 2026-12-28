# SharePoint and OneDrive

Status: current.

If your procedures and policies live as files in SharePoint document libraries, the SharePoint and OneDrive app keeps a
knowledge base current with the files you pick, so agents answer from the latest version and cite it instead of an old
copy.

## Connect SharePoint

<!-- site: steps -->
1. **Turn on the app.** A team admin opens **Data Gateway › Connected apps**, finds SharePoint and OneDrive, and presses **Turn
   on**. Enter your Microsoft 365 tenant ID, which the Entra admin center shows on its Overview page, or leave the default to let any
   work account sign in. The app signs in through Ops AI's own Microsoft app unless you [bring your own](sign-in-oauth.md#bring-your-own-oauth-app).
2. **Sign in the team login.** Use a Microsoft 365 account that can read the libraries. The first sign-in in a tenant may
   need a Microsoft 365 admin's approval.
3. **Add a source.** In **Knowledge bases**, open a knowledge base, press **Add data source**, choose **From your apps** and pick SharePoint and OneDrive. Search
   for sites, then pick whole sites or single document libraries.
4. **Sync.** Press **Create and sync**. The **Documents** tab lists each file as it is indexed.

You can add the same source from the command line, once you have signed in with `opsai login` (see the
[Quickstart](../quickstart.md)):

```bash
opsai kb scopes --plugin opsai.sharepoint --source files --query "Lending"   # find the site
opsai kb add-source "Lending policies" --kb kb_... --plugin opsai.sharepoint --source files --value sites=<site id>
opsai kb sync kb_...
```

## Check indexing

The **Documents** tab lists the source's files as indexed, and the knowledge base's **Test** panel answers a question from
them with the file cited. After that, each sync fetches only what was added, changed or deleted, so the base follows the library without anyone touching it.

<!-- site: before-after caption="Policy files copied by hand, and a knowledge base that follows the library" -->
- **Copied by hand**: Each policy change waits for a person to remember it.
  - Agents keep quoting last quarter's version
  - Nobody notices until a customer does
- **With the app**: Each sync fetches only what was added, changed or deleted.
  - Agents answer from the latest version
  - The answer cites the file

## Files and tools

| Kind | What |
|---|---|
| Knowledge source | The files in the sites and libraries you pick. Later syncs fetch only what was added, changed or deleted |
| Loading tools | List files, read one file, list the changes since the last sync, and find sites and their libraries. For syncs, previews and pickers; nobody is offered them for an agent or a workflow |

## Source options

Files in a OneDrive stay unreachable until an admin enters your tenant's `-my.sharepoint.com` address in the app's **Settings** tab.


| Option | What it does | Default |
|---|---|---|
| Sites | Takes in every document library of each site | None |
| Libraries | Takes in only these libraries, from any site or from a OneDrive | None |
| Include | Path patterns to take in, where `**` crosses folders | Everything |
| Exclude | Path patterns to leave out. Exclude wins over include | Nothing |
| Schedule | When the source syncs | Daily at 02:00 |

## Permissions requested

| Permission | Why |
|---|---|
| Read items in all site collections (Sites.Read.All) | To find sites and libraries |
| Read all files the signed-in account can read (Files.Read.All) | To read the files |
| Stay signed in (offline_access) | So that syncs keep running after the first token ends |

Ops AI only reads. It never writes to SharePoint or OneDrive.

## Sign-in refused

| Message | What to do |
|---|---|
| A Microsoft 365 admin needs to approve Ops AI's access | An admin grants consent for the tenant |
| The client secret is wrong or has expired | Enter a current secret from the Entra app registration on the app's **Auth configs** tab |
| Access was not given in Microsoft 365 | Press **Connect** again and accept |

A bank that signs in with a certificate instead of a client secret follows [Sign in with a
certificate](sign-in-certificates.md).

## Not covered

- Each connection has one team login, and signing in with each person's own Microsoft account is not available.
- Ops AI reads files with the team login's access, which can be wider than each reader's. Put only files that the whole team may read in the source.

## Next

<!-- site: cards -->
- [Answer questions from your documents](../use-cases/answer-from-documents.md): The knowledge base from start to finish.
- [Confluence](confluence.md): The same for wiki spaces.
