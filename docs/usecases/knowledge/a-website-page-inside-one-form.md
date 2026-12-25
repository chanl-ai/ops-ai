# A website page inside one form is indexed with its text

Status: passing. Id: `uc-1200`. Service: `kb-service`. Layers: api.

Short title: A website page inside one form is indexed with its text

## Story

As a builder at a hospital, I want the visitor pages of our website to be searchable whatever markup the site wraps
them in, so that staff asking about visiting hours get the page's own words and not an empty document.

## People

| Person | Role | Does what |
|---|---|---|
| The builder | builder | Makes the knowledge base and the source, syncs it, opens each document's pieces and searches the base |
| The security admin | admin of the Security team | Allows the site's host before the first sync |

## In this example

In this example we will crawl three pages: visiting hours, whose whole body sits inside one form as a forms framework
serves it; parking, with a small search form above its main content; and a restaurant's page whose main content has a
section classed `menu-item` and a section with the id `cookie-policy`, beside a real menu of links. It assumes the
website plugin is on for the team and the site's host is allowed.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a website source and its three pages are indexed | api | 1 | 1 |
| S2 | The page inside one form is indexed with its headings and paragraphs, and a search returns a fact from it | api | 2, 3 | 2 |
| S3 | A small search form is left out while the page's main text is kept | api | 4 | 4 |
| S4 | Sections of the main content named like a menu or a cookie notice are indexed, and the menu of links is not | api | 5 | 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector, and OPA | `make db-up` |
| kb-service, files-service, documents-service and tools-service | `website()` in `lib/html_pages.py`, on the run's own ports and database |
| The website plugin | The plugins checkout beside this one, or `OPS_PLUGINS_REPO` |
| A site to crawl | `lib/fake_help_site.py` serves the pages on https; a security admin allows its host first |

Run: `make usecase-test UC=uc-1200 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Create a website source over the site's `/visit/` and `/dining/` pages and sync it | Three documents, each indexed |
| 2 | Open the visiting hours document's pieces | The three paragraphs are there, under the headings Children's ward and Intensive care |
| 3 | Search the base for how many visitors intensive care admits | A passage with "two visitors at a time", citing the visiting hours page |
| 4 | Open the parking document's pieces | Both paragraphs of the main content; neither the search form's label nor its button |
| 5 | Open the restaurant document's pieces | The dish and the cookie policy paragraphs under their headings; no link of the menu outside the main content |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1200-api.py` | passing |

The pages are crawled by a website source, which removes page furniture and keeps the main content only by default.
The checks read what was indexed from `GET /v1/items/{id}` (`detail.chunks`) and from `POST
/v1/knowledge-bases/search`. No model is called.

## Non-vacuous check

Step 2 fails when a form is dropped whatever it holds, and step 5 when a section is dropped for its class or id alone.
Seen failing by reading the same page with the reader as it was before the fix: the visiting hours page and the
restaurant page each gave no text at all (249 and 268 characters removed), so step 1 also reads failed for them. Step
4 is the pair that keeps the fix honest: a real search form must still go.
