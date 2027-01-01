# Website

Status: current.

If your public help pages, rate sheets and product terms change on your website first, a website source keeps a
knowledge base current with the pages you pick, so agents quote today's page and cite it instead of an old copy. The
source follows the site's sitemaps, and its links if you ask it to, within the rules you set. It never requests a page
that the site's robots.txt refuses. You do not need to sign in to anything.

## Add a website source

<!-- site: steps -->
1. **Add the source.** In **Knowledge bases**, open a knowledge base, press **Add data source** and choose **Website or sitemap**. Enter the start
   pages or sitemap addresses of one site.
2. **Set the rules.** Add include and exclude paths such as `/lending/**` and `/archive/**`, how many links deep to
   follow, and the most pages to take in.
3. **Get the host approved.** If the site's host is not on the egress list, the source reads **Waiting for an admin to
   approve** the host. A Security admin adds it in **Settings › Govern › Security › Egress**.
4. **Preview.** The preview lists the first pages the source would take in, each with its outcome: fetched, excluded by a
   rule, refused by robots.txt, or needing JavaScript. Nothing is stored yet.
5. **Create and sync.** The **Documents** tab lists each page as it is indexed.

## Check indexed pages

Pages that match your rules are indexed. Ops AI never requests the pages you excluded or the pages that robots.txt refuses. Ask
the knowledge base's **Test** panel about a page and the answer cites it. Each later sync reads only what changed, so a
rate change on your site reaches the agent at the next sync.

A comparison of plans is read as a table with its column names, and an answer folded under its question is read when
the page publishes it as FAQ data. Text that a page repeats for phones is read once.

If you skip the preview, a rule that is too wide or too narrow shows up only after the whole sync has run.

## Source options

| Option | What it does | Default |
|---|---|---|
| Start pages | Start pages or sitemap addresses, all on one site | Required |
| Follow links | Follows links from the pages it reads, as well as the sitemaps | Off |
| Depth | How many links deep to follow, from 1 to 5 | 3 |
| Most pages | A cap on the pages taken in, up to 5000 | 1000 |
| Include, exclude | Path patterns, where exclude wins | Everything, nothing |
| Rate | Requests per second to the site, from 0.2 to 5. The site's robots.txt Crawl-delay can make it slower | 1 |
| Schedule | When the source syncs | Daily at 02:00 |

## Keep pages current

<!-- site: decision caption="What the next sync does with a page, by what happened at the site" -->
- **What happened to the page?**
  - **It changed**: Only that page is fetched again, and it becomes a new version.
  - **It left the sitemap**: It leaves the knowledge base and search.
  - **It answers 404 or 410**: It stays after the first miss and is removed after the second.

If the site cannot be read in full, for example because its sitemap answers with a server error, the sync removes no
pages and says what it could not read. The next sync that reads the whole site removes the pages that left.

## When a site moves

If every start page leads to another site, the preview says where the site moved. Press **Use address** to put the new
address in the form; the preview then reads the site there. A source that already exists stops syncing with the same
message: open its **Settings** and change the start pages. The new host is approved like any new site.

## Unreadable pages

- Each source covers one site, so add a source for each site.
- Pages behind a sign-in cannot be read.
- A page that shows its text only through JavaScript is flagged in the preview, and the source does not run JavaScript.

## Agents and the Website app

The app loads knowledge and gives agents no tools, so its page under **Connected apps** has no **Tools** tab. An agent
answers from the pages it loaded once the knowledge base is added to the agent.

## Next

<!-- site: cards -->
- [Answer questions from your documents](../use-cases/answer-from-documents.md): The knowledge base from start to finish.
- [Integrations](overview.md): Every app Ops AI ships with.
