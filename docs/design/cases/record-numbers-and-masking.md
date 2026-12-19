# Record numbers stay readable, personal numbers stay hidden

Status: draft for review. Today's behaviour was reproduced from the code on the develop branch; nothing proposed here is built until its branch merges.

Case numbers, ticket numbers, order numbers, invoice numbers and a customer record's own id already stay readable in
chat, run views and tasks, while personal values show as "Hidden" and a digit-only account number stays hidden under any
field whose name ends in id. An earlier build of the same outcome was not merged, and the shipped version is stricter than
it was. What still falls short is narrower: some ways of writing a record's label or field name are not recognised
("Case #", a bare "case" key, "case-00045120"), the words that count as a record are fixed in code, and a few screens
draw a masked value as a raw bracket token. Custom CRM fields (`Case_Number__c`, `Tax_ID__c`, `Bank_Account__c`) and
an IBAN under a member id are handled by pull request 711, which lands first; this page builds on it.
This page lists each gap with the output that shows it, the rule that closes it, the one setting a team needs, and the
tests that must fail first.

## Pitch

| | |
|---|---|
| Problem | A claims lead, a loan officer or a travel agent reading a chat or a run needs the case, claim or booking number to act, and must not see an account number. Develop gets most of this right; some label spellings and a few screens still land on the wrong side |
| Journey | A claims lead opens a run and reads "Case #00044817 is waiting on the beneficiary change for account (number hidden)". She copies the case number into the helpdesk. No account number appears on any screen, whether the field is `AccountId`, `Account_Number__c` or a "Case #" label |
| Thinnest solution (phase 1) | Read a name the same way in a row as in text (the `#`, a bare record word, a hyphen after a record word), pin the member id rule with a test, and word every hidden value through the one console helper. No new setting and no new route |
| Phase 2 | A team adds its own record words (claim, booking) in one setting, so nothing about a customer's records is fixed in code |
| Phase 3 | A team names fields that always mask; a hover line on "Hidden" that says why |
| Out of scope | Masking names; what a model reads; who sees real values on a task; logs |
| Owner decisions | Three: the default record words, lettered account numbers under an id (decided), the in-sentence word (see Decisions) |

## Scope

| | |
|---|---|
| In, phase 1 | The name rules that decide whether a value is a record's own number or personal data; the console wording of a masked value on every screen that draws a service value; what a person sees for a hidden value; the tests for both |
| In, phase 2 | The record words as a team setting, with its grid cell, validation and screen line; the call sites that pass the team's words to the one masker |
| Out | Masking names (no pattern finds them without a model call, as the masker's guide says); what a model sees in tool results and records (it reads real values within a turn, E34); typed chat values with `chatMaskTypedValuesForAi` on are in scope only as far as this page's rules decide which numbers stay readable (see "Where this meets the own-message page"); who sees real values on a task (the `reviews.decide` cell, unchanged); logs (they keep the built-in words, no team is known there) |
| Later, phase 3 | A team names fields that always mask; a hover line on "Hidden" that says why; a Luhn check on 13 to 19 digit runs |

## Traceability

| Serves | How |
|---|---|
| Problem statement, component 4 (redaction) and knowledge requirement 7 | Redaction keeps what a person must act on (a record's number) and hides what identifies a person |
| Decision D31 and row E34 of the roles and permissions page | One masker for every reader; the console words the tokens; a team may turn masking off (`aiStepsMaskPersonalData`) |
| Use cases `uc-agents-6` (a case record keeps its ids readable) and `uc-265` (personal data masked) | The proofs this design extends rather than replaces |

## Today's behaviour, reproduced

Method: the masker's source on develop was loaded and each row below is its actual output (`mask` for text, `masked`
for a JSON value, `StreamMasker` for a stream). The repository's own test suites were not run for this page. Console
claims are read from code and marked **read**; no browser walk was made as an admin or a member.

### Kept readable, as intended (run)

| Input | Shown |
|---|---|
| `{"CaseNumber": "00044817"}`; `case_id`, `ticket_id`, `orderId`, `invoiceId`, `orderNo` (a number), `workOrderNumber` | As written |
| A row `{label: "Case number"}`, `"Case no."`, `"Case ID"` | As written |
| `AccountId: "001300000000ACMAA2"` and `Account.Id` (a CRM Account's own id, 15 or 18 characters, with a letter in it) | As written |
| Text: "Case 00045120: Update the beneficiary", "case_number 00045120", "Case #00045120", `{"CaseNumber": "00045120"}` | As written |
| An id glued to letters: `ContactId: "0033000000F3aBcAAJ"`, `fil_13cf…`, `wfrun_2738…` | As written |
| `customer_id: "CUST-0042"`, `memberId: "CHQ-2219"` (no digit run) | As written |

### Hidden on purpose (run; row E34 and the tests assert it)

| Input | Shown |
|---|---|
| `memberId`, `ContactId`, a bare `Id`, `customer_id`, `beneficiary_id` holding 8 to 17 digits, text or a JSON number | `[account]` |
| `callerId: "(415) 555-0134"`; text "Call 4155550134" | `[phone]`; `[account]` |
| `caseNumber: "123-45-6789"`, `"415-555-0134"`, `"dana@acme.example"` | `[SSN]`, `[phone]`, `[email]`: a value's shape beats a record name |
| A row whose label says SSN and whose key says CaseNumber | `[SSN]`: a personal data name anywhere in a row wins |
| `accountNumber: "001300000000ACM"` (the Account id's shape under a bank account's name) | `[account]` |
| `caseworkerId`, `caseOwnerId`, `ticketRequesterId`, `showcaseId` (a record word that is not the field's own subject) | `[account]` for 8 or more digits |

### Where it stops (run unless marked)

| # | Input | Shown today | Why |
|---|---|---|---|
| G1 | A row labelled "Case #", "Ticket #" or "Order #" holding `00044817` | `[account]`, while the text "Case #00045120" is kept: the two readers disagree | `_words` drops the `#`, leaving one word with no identifier word after it (`packages/ops_pii/src/ops_pii/__init__.py:150`, `:211-221`) |
| G2 | `Case_Number__c: "00044817"` (a custom CRM field) | `[account]` on develop; kept on pull request 711 | The marker `__c` reads as a word that is not an identifier word |
| G3 | The same marker on personal data: `Tax_ID__c: "98-7654321"`, `Account_Number__c: "ACCT00123456789"` or an IBAN | **Shown in full** on develop; masked on pull request 711: no name rule fires and no value pattern matches a dashed tax id, a lettered account number or an IBAN (a digit-only value is still masked by the text reader; `SSN__c` is masked because `ssn` needs no identifier word) | `field_kind` reads `__c` as a stray word (`:166`); a personal-data leak, not an over-mask |
| G4 | A bare key or label `case`, `ticket`, `order` holding `00045120` | `[account]`, while the text "case 00045120" is kept | A record word needs at least one identifier word after it (`:219`) |
| G5 | `claimNumber`, `policyNumber`, `loanNumber`, `reservationNumber`, `bookingRef`, `requestNumber`, `incident_number: "00012345"` | `[account]` | Four record words, fixed in code (`:197`) |
| G6 | Text "case-00045120"; "Cases 00045120 and 00045121"; "case numbers 00045120, 00045121" | `case-[account]`; both masked; the second masked | The text reader accepts a space or one of `: = # >` after the record word, not a hyphen, and keeps only the number that follows it (`:44-51`) |
| G7 | `order_id: "1234567890123"` (13 digits), a 16 digit tracking number | `[card]` | A record number never overrides the card shape (`:230`) |
| G8 | An IBAN under `memberId` or `beneficiaryId` | Shown in full on develop; masked on pull request 711 (`ACCT00123456789` stays readable by decision, B10) | A digit run glued to letters is never an account number (`:39`); the same value under `accountNumber` is masked |
| G9 | In a sentence, a phone typed with no separators, a loan id or a member id | Drawn "(account number hidden)" | One word for every 8 to 17 digit run (`apps/console/src/lib/masked-values.ts:11`) **read** |
| G10 | The run story's case facts, a document read's value cells, and the document read's edit inputs | A raw token such as `[account]` | These screens draw the service's string and do not import the wording helper (`apps/console/src/components/workflows/run-story.tsx:66-73`, `apps/console/src/components/reviews/document-read.tsx:59,136-138,182,185`) **read** |
| G11 | The task page and the case page | **Unverified**: neither imports the helper (`grep` over the console finds it in chat, widgets, `ReadableValue` and `JsonBlock` only), and the masked values of a task read by a person without `reviews.decide` reach them as tokens | Row E34 says the console words a token "wherever it shows a value"; the code does not yet keep that promise |

### Why over-masking costs more than a reading problem

The conversation keeps masked records (`packages/ops_agent_kernel/src/ops_agent_kernel/pii.py:86-110`). A later step
that reads a masked input is told its check could not run and does not pass
(`packages/ops_agent_kernel/src/ops_agent_kernel/steps.py:248-269`). A record number hidden by mistake therefore
breaks the next call on that record, and an account number shown by mistake reaches a reader the masking exists to
protect (a person without `reviews.decide` on a task, or anyone reading a run while the team's masking setting is on).
The design is fail-closed for personal data and exact for a record's own number, and each row of G1 to G8 and each new
rule below is measured on both.

## What already does this job

| Part | Where | Role |
|---|---|---|
| Text masker | `packages/ops_pii/src/ops_pii/__init__.py:297` (`mask`) | Patterns for SSN, card, phone, email and 8 to 17 digit runs |
| JSON walk | `:340` (`masked`) | The one walk by key; a task view, a run's story and logs call it |
| Stream masker | `:497` (`StreamMasker`, `HOLD` 32 at `:26`) | Holds a record word or field name until its value arrives |
| Personal data names | `:166` (`field_kind`) | SSN, account, card and tax names, with identifier words |
| Kept-whole decision | `:200-237` (`_is_account_record_id`, `_names_a_record_number`, `_kept_id`, `_shown_as_is`) | The single owner of "this value stays readable" for a key, a row, an object, XML and a labelled text |
| Tokens | `:474` (`PLACEHOLDERS`) | Seven tokens the console must word |
| Console wording | `apps/console/src/lib/masked-values.ts:6-66` | "Hidden" for a whole value, "(<word> hidden)" in a sentence; forms, button replies and link text left alone; `inputShown` gives an empty input with the placeholder "Hidden" |
| Console users of it | `components/chat/message-view.tsx:169`, `chat/widgets.tsx:359`, `chat/widgets/app-cards.tsx:311`, `chat/widget-layout.tsx`, `chat/widgets/kind-view.tsx`, `chat/connection-required-card.tsx`, `shared/readable-value.tsx:92`, `shared/json-block.tsx:47` | Chat and every run, tool and log sheet that uses `ReadableValue` or `JsonBlock` |
| Team switch | `aiStepsMaskPersonalData` (`packages/ops_access/src/ops_access/policies.py`; row at `docs/architecture/roles-and-permissions.md:377`), changed with `workflows.manage` | On by default |
| Who sees real values | `sees_real_values` in `services/agents-service/src/ops_agents/api/hitl_facade.py`; `reviews.decide` | A task's real values go to whoever may decide it |
| The rule | `docs/architecture/roles-and-permissions.md:541` (E34) | The written contract, including the stopgap note |
| Tests | `services/agents-service/tests/unit/test_pii_masking.py:74-276`; `apps/console/src/lib/masked-values.test.ts`; use cases `uc-agents-6`, `uc-265` | Record shapes, personal-wins, id-shaped numbers, word map |

No second masker, word map or walker is added by this design.

## Judgement of the earlier build

The earlier build (three commits: red tests, a fix, and a follow-up that masks account numbers under any field ending in
id) is read from its diff. It is superseded; none of it merges.

| Part | Verdict | Reason |
|---|---|---|
| Keep case numbers and record ids, mask account numbers under any id | Already met on develop, more strictly | Develop keeps a value only when the field names the record (`CaseNumber`) or is the Account's own id (`AccountId`) and the value has the Account id's shape; it never keeps a value because it is id-shaped |
| Keep a Salesforce-shaped id under any field ending in id | Drop | A `memberId` or `ContactId` holding a digit run is as likely an account number as a record id; the earlier build's own follow-up reversed this |
| Console: replace every token in every string at any depth | Drop **read** | It rewrites a form's `fields` and `values`, a button's `reply` (sent back as the next message) and the text of a markdown link; develop's helper leaves each alone and its test reads the token list from the masker |
| Console: new wording in `json-block` and `readable-value` | Already on develop | Both import the helper (`json-block.tsx:47`, `readable-value.tsx:92`) |
| A test of four id names against four numbers | Drop | Develop's `test_an_id_shaped_number_is_masked_as_it_is_in_text` (`test_pii_masking.py:249-275`) covers twelve names and values, both readers |

## Domain model

| Name kind | Decided by | Value shown |
|---|---|---|
| Personal data name (`ssn`, `account`, `acct`, `iban`, `card`, `tax` with identifier words) | `field_kind` | Always masked, unless empty or `team` or `own` under a bare account name |
| Record number name (a record word, then only identifier words or `#`; the custom-field marker is dropped first, by pull request 711) | `_names_a_record_number` | Kept when one id-shaped run that no pattern reads as SSN, card, phone or email |
| Account record id name (`AccountId`, `Account.Id`; a custom lookup such as `Account__c`) | `_is_account_record_id`, `_is_salesforce_id` (pull request 711) | Kept when it has the CRM Account id's shape and, under a marked name, a valid Salesforce checksum; a field named for a number (`_NAMES_A_NUMBER`: `Account_Number__c`, `Bank_Account__c`) is masked whatever the value's shape |
| Plain id name (ends in an identifier word) | `_names_an_id` | Read as text: 8 to 17 digits masked, a JSON number included |
| Any other name | The text reader | Patterns only |

| Token | Written for | Whole value (console) | In a sentence (console, proposed) |
|---|---|---|---|
| `[email]` | Email | Hidden | (email hidden) |
| `[SSN]` | SSN, with or without dashes | Hidden | (SSN hidden) |
| `[card]` | 13 to 19 digits | Hidden | (card number hidden) |
| `[phone]` | Phone with separators | Hidden | (phone hidden) |
| `[account]` | 8 to 17 digits, or any value under an account name | Hidden | (number hidden), today (account number hidden) |
| `[tax ID]` | Value under a tax name | Hidden | (tax ID hidden) |
| `••••` | Digits after "account", "card ending", "last 4" | Stays | Stays |

## Behaviour

Each statement is a test (see Acceptance tests). "Changed" marks what develop does not do today.

| # | Statement | State |
|---|---|---|
| B1 | A value under a record number name is shown as written when it is one id-shaped run that no pattern reads as SSN, card, phone or email | Unchanged |
| B2 | A `#` in a name or label reads as the word number ("Case #" is a record number name) | Changed (G1) |
| B3 | A trailing custom-field marker (`__c`) is not a word of the name. A field named for a number always masks, even when its value has the shape of a CRM record id. Under any other marked name, a value is kept only when it is a valid checksummed Salesforce id | Shipped by pull request 711, not rebuilt here. A field named for a number (`Account_Number__c`, `Bank_Account__c`, `IBAN__c`, `Tax_ID__c`, `SSN__c`) always masks, even a value shaped as a CRM id; a lookup keeps only a valid checksummed Salesforce id (probe on that branch: `Account__c: "001300000000ACMAA2"` kept, `Bank_Account__c` with the same value `[account]`) |
| B4 | A bare record word as a key or label (`case`, `ticket`, `order`, `invoice`) is a record number name, as the text reader already treats it | Changed (G4) |
| B5 | In text, a hyphen after a record word counts as the space ("case-00045120") | Changed (G6, first form only) |
| B6 | A personal data name anywhere in a key or row wins over a record name, and a value's SSN, card, phone or email shape wins over both | Unchanged, pinned for the new names |
| B7 | A team's record words add to the built-in four; they never remove one; a word the personal data rule owns, or a word that names a person or party, is refused (the list under Settings) | Changed, phase 2 (G5) |
| B8 | Logs and any reader that knows no team use the built-in four | Unchanged, pinned in phase 2 |
| B9 | A value under a plain id name with 8 to 17 digits is masked, a JSON number included; a short number (under 8 digits) is readable | Unchanged |
| B10 | A value under a person or party id name (`memberId`, `customer_id`, `beneficiaryId`) that has letters in it is masked only when it passes the IBAN shape and its mod-97 check (`[account]`), or the card-number check (`[card]`). Any other lettered value stays readable: a Salesforce-id-shaped value (`003300000000ABCAA2`), because the next step needs Contact ids, and a lettered number such as `ACCT00123456789`. A digit-only value keeps B9: 8 to 17 plain digits under a member id stay hidden, because they cannot be told apart from an account number (decided 2026-12-19); the IBAN and card checks apply only to values with letters | Shipped by pull request 711 (probe: `GB82WEST12345698765432` `[account]`, the same IBAN with a wrong check `GB00…` readable, `ACCT00123456789` and `003300000000ABCAA2` readable); phase 1 pins it with T6 |
| B11 | A second number in a list, a plural ("Cases 00045120 and 00045121") and a 13 to 19 digit record number stay masked | Decided (G6, G7) |
| B12 | The console draws every service value that can hold a token through the one wording helper, puts no token in an input, and sends tokens back to the service unchanged | Changed (G10, G11) |
| B13 | A sentence token for `[account]` reads "(number hidden)" | Changed (G9, owner decision 3) |
| B14 | In text, an id-shaped value holding a digit right after "bank account" or "account" is masked `[account]`, with or without a colon, the same as the `Bank_Account__c` field. "the team account" and `AccountId: 001300000000ACMAA2` stay as written | Changed (review blocking 1; decided 2026-12-19). Also a fix on pull request 711's masker: `bank account ACCT00123456789` shows in full there today |

## Failure modes

| Failure mode | Behaviour | Seen today |
|---|---|---|
| An id that is really an account number: `memberId: 123456789012` | Masked `[account]` | Yes, run |
| An IBAN under `memberId` | Masked `[account]` when its mod-97 check passes (B10) | **Shown** on develop (G8); masked on pull request 711, run |
| The same with letters first and no IBAN check: `memberId: ACCT00123456789` | Readable (B10); a lettered party id is as likely a CRM or member id the next step needs | Readable, run; accepted |
| An account number written under the Account id's name and shape: `AccountId: "001…"` | Kept (it is the CRM record's id) | Kept, run; a bank account number with a letter and a `001` start under `account_id` is the residual |
| A case number that looks like a phone number, dashed: `ticketNumber: "415-555-0134"` | `[phone]` | Yes, run |
| The same as a plain run: `ticketNumber: "4155550134"` | Readable: the field names the record, and the text reader keeps "Case 4155550134" the same way | Readable, run; accepted (decision D8) |
| A case number shaped as an SSN: `caseNumber: "123456789"` | Readable; dashed `123-45-6789` is `[SSN]` | Same; accepted |
| A custom CRM field for a tax id or account number: `Tax_ID__c`, `Account_Number__c` holding a lettered value or an IBAN | Masked: a field named for a number always masks | **Shown** on develop (G3); masked on pull request 711, run |
| A custom lookup to the Account object holding a CRM Account id: `Account__c: "001300000000ACMAA2"` | Kept (the CRM record's id, which the next call needs) | Kept, run on pull request 711 (valid checksum) |
| The same lookup holding a digit-only number: `Account__c: "4401235567"` | Masked | Masked, run |
| A custom bank account field holding the Account id's shape: `Bank_Account__c: "001300000000ACMAA2"` | Masked: a field named for a number always masks, even a value shaped as a CRM id (B3) | Masked on pull request 711, run; its test row failed first |
| A bank account number that happens to have the Account id's shape under a custom Account lookup | Kept | Kept, run; the same residual as under `AccountId`, accepted (decision D15) |
| A record word inside another word: `caseworkerId`, `showcaseId` | Masked | Yes, run |
| A person's id beside a record word: `caseOwnerId`, `ticketRequesterId` | Masked | Yes, run |
| A record word cut across two stream chunks: "case_number" then "00045120" | Number kept, a later account number masked | Yes, run at four cut points |
| A token written back by a form or button | Never: forms and replies keep the service's tokens | Yes **read** (`masked-values.ts:33-40`); the document read's edit input is a second route (G10) |

## Settings

| Setting | Default | Who may change it | The screen line that states the default |
|---|---|---|---|
| `recordNumberWords` (new, phase 2) | The built-in four: case, ticket, order, invoice. A team adds words; the four stay | The Security team, through `settings.manage` (one install-wide list: `per_team` off, `held_in` "security", as `packages/ops_access/src/ops_access/policies.py:36-41` defines them). Adding a word shows more numbers to everyone who reads under the masking, so it is a loosening and no other team holds it | "Case, ticket, order and invoice numbers stay readable. Add other words your records use, such as claim or booking. Personal data stays hidden whatever the word." |
| `aiStepsMaskPersonalData` (existing, touched: the new words apply only where it masks) | On | `workflows.manage` | The existing "Redact personal data" line; unchanged |
| Fields that always mask (phase 3, `maskedFieldNames`) | Empty | `settings.manage` in the Security team | "No extra fields are always hidden. Add a field name that holds account numbers under a name we do not recognise." |

Not settings: the token wording ("Hidden", "(number hidden)") is one product wording, not a customer choice, and the
personal data names are the masker's floor, which no setting loosens.

A new word is checked when it is saved: 2 to 24 letters, lower case, at most 20 words, and none that the personal data
rule owns (`account`, `acct`, `iban`, `card`, `ssn`, `tax`, `taxpayer`, and every word `field_kind` reads), and none
that names a person or party (`member`, `customer`, `client`, `contact`, `beneficiary`, `patient`, `user`, `person`,
`employee`, `caller`, `borrower`, `applicant`, `holder`, `policyholder`): a number under such a name is the person's own.
The words apply to chat, runs, batches and activity; they never apply to a task view, which follows the `reviews.decide`
cell alone (E34). The list sits beside the existing `kind="names"` policies (`policies.py:28`, `:51-54`, `:436-447`) and
uses their validation.
A refusal reads: "'account' names personal data, so it cannot be a record word. Use a word for the record itself, such as
claim or booking." A person without the cell reads: "Only the Security team changes which numbers stay readable. Ask an
admin on the Security team." (the wording guide's refusal shape: the role, and what to ask).

## API

| Operation | Phase | Notes |
|---|---|---|
| `GET /v1/policies` lists `recordNumberWords` | Phase 2 | The generic policy route; no new route |
| `PUT /v1/policies/recordNumberWords` | Phase 2 | Needs `settings.manage` held in the Security team (one install-wide list); 400 `policy_value` for a refused word, too many words or a bad length; idempotent (the value replaces the list) |
| Masked reads (chat, runs, tasks, batches, activity) | Phase 1 | Same shape and tokens; only which values are tokens changes (B2 to B5) |

The OpenAPI documents and the SDKs need no change if the policies route is generic. **Unverified**: confirm that the
catalogue accepts a list value and that the generated clients type it.

## Changes per layer

Sizes: XS under an hour, S a day, M two to three days, L a week. Impact is what a person notices.

| # | Change | Files | Size | Impact |
|---|---|---|---|---|
| 1 | Phase 1. Name reader: `#` reads as number; a bare record word is a record name; a hyphen after a record word in text. The custom-field marker, the Account lookup and the number-named fields are pull request 711's and are not touched | `packages/ops_pii/src/ops_pii/__init__.py` (`_words`, `_names_a_record_number`, the text reader's separator) | S | High: "Case #" labels and bare `case` keys stay readable |
| 1b | Phase 1. Member id rule (B10): no code change, pull request 711 already behaves this way; T6 pins it so a later change is a decision | `services/agents-service/tests/unit/test_pii_masking.py` | XS | Medium: Contact ids stay usable, IBANs and cards stay hidden |
| 2 | Phase 1. Console: every screen that draws a service value uses the one helper; a token never fills an input (`inputShown`); the case facts, document read cells and inputs, task and case values | `apps/console/src/components/workflows/run-story.tsx`, `apps/console/src/components/reviews/document-read.tsx`, the task and case components (**unverified**: found by walk), `apps/console/src/lib/masked-values.ts` | M | High: no raw `[account]` on a screen |
| 3 | Phase 1. `[account]` reads "(number hidden)" in a sentence | `apps/console/src/lib/masked-values.ts:11`, `masked-values.test.ts` | XS | Low to medium |
| 4 | Phase 2. Record words as a team setting, passed into the one masker | `packages/ops_access/src/ops_access/policies.py` (catalogue, validation); `packages/ops_pii/src/ops_pii/__init__.py` (`mask`, `masked`, `StreamMasker` take `record_words`, default the built-in four); the agents-service call sites that read `aiStepsMaskPersonalData` (`api/hitl_facade.py`, `api/run_story.py`, `api/run_trace.py`, `api/routers/tasks.py`, `batches.py`, `activity.py`, `engine.py` **unverified list**); the kernel's `pii.py` for chat; `apps/console/src/lib/policy-default-label.ts` | L | Medium: lenders, insurers and travel teams get their own numbers readable |
| 5 | Phase 3. A hover line on "Hidden" naming why (D24 of the roles page: a control a person cannot use says which cell or policy) | `apps/console/src/lib/masked-values.ts` consumers; one string per cause | S | Low |
| 6 | Phase 3. A team names fields that always mask | policies catalogue, `ops_pii`, the same call sites as 4 | M | Medium |
| 7 | Phases 1 and 2, with each phase's change. Docs: E34 row, the settings row, the masker's guide, the two use case pages | `docs/architecture/roles-and-permissions.md`, `packages/ops_pii/CLAUDE.md`, `docs/usecases/agents-service/a-case-record-keeps-its-ids-readable.md`, `docs/usecases/agents-service/personal-data-masked.md` | XS | Needed |

Layers with no change: the store (no table), the SDKs and CLI (generic policy route), plugins, events.

## UI mapping and wording

No layout changes, so there is no mock. Each region keeps its existing component; only the string a value is drawn
with changes. The wording guide has no entry for a hidden value, so these rows apply its general rules (sentence case, the
role named in a refusal, no system words).

| Screen | Component today | What it draws for a token | After |
|---|---|---|---|
| Chat message | `message-view.tsx:169` | "Hidden" or "(<word> hidden)" | Same, with the B13 word |
| Chat cards and widgets | `widgets.tsx`, `widget-layout.tsx`, `kind-view.tsx`, `app-cards.tsx` | Same; inputs empty with placeholder "Hidden" | Unchanged |
| Run, tool and log sheets | `ReadableValue`, `JsonBlock` | Same | Unchanged |
| Run story: the case's customer and facts | `run-story.tsx:66-73` | Raw token (**read**) | "Hidden" through the helper |
| Document read: value cell, edit input, "Corrected, read as" | `document-read.tsx:59,136-138,182,185,189` | Raw token (**read**); the input starts at the token | Cell "Hidden"; input empty with placeholder "Hidden"; a field the person did not type is never sent |
| Task page, case page | not found importing the helper (**unverified**) | Walk as a person without `reviews.decide` to confirm | "Hidden" |
| Settings screen: record words | The generic policies screen | n/a | Line from the Settings table; empty state "No extra words yet" / "Only case, ticket, order and invoice numbers stay readable. Add a word your records use, such as claim or booking." Loading and error states are the policies screen's own (**unverified** that it draws a list value) |

| Where | String |
|---|---|
| Whole masked value | Hidden |
| Inside a sentence | (email hidden), (SSN hidden), (card number hidden), (phone hidden), (number hidden), (tax ID hidden) |
| Hover line (item 5, phase 3) on a task, shown to a person without `reviews.decide` | "Hidden. Only people who can decide this task see it. Ask a team approver." |
| Hover line (item 5, phase 3) on a run or batch | "Hidden by your team's Redact personal data setting." |

Rival check: the product research holds thirteen vendor dossiers. Four mention masking or redaction (n8n, OneTrust, IBM
watsonx.governance, Slite) and none covers how a record number stays readable beside masked values, so fewer than two
cover this screen. n8n hides a whole run's data behind a reveal permission, by policy and not by data type, on its
Enterprise plans (<https://docs.n8n.io/deploy/host-n8n/configure-n8n/security/redact-execution-data.md>). OneTrust
describes runtime guardrails that "block, redact, route", which the research marks as claimed from marketing pages.
No dossier covers inline display of a masked value or a configurable list of readable record words, so the choice here
follows the shipped chat and run screens.

## Security, audit and evidence

| Question | Answer |
|---|---|
| Who sees real values on a task | Unchanged (E34): whoever `can()` allows `reviews.decide` in the task's deciding team, or `canDecide` allows now; a person without that cell sees the task's personal data masked, its ids, state and team kept. Non-person callers are read as E34 reads them |
| Who sees real values elsewhere | Unchanged (E34): a run's reads and events, a batch's page and `results.csv`, and activity follow `aiStepsMaskPersonalData` for every reader; a task view follows the `reviews.decide` cell and not that setting |
| Who may change the record words (phase 2) | The Security team, through `settings.manage` (one install-wide list: `per_team` off, `held_in` "security"), checked by `can()`. The words never apply to a task view |
| Who may turn masking off | Unchanged: `workflows.manage` (`aiStepsMaskPersonalData`); record words have no effect where masking is off |
| What the words can never do | Unmask a personal data name (`field_kind` runs first), unmask a value shaped as SSN, card, phone or email, or reach logs |
| Audit | A policy change is audited like every policy change; **unverified**: confirm the event and that it holds the old and new list |
| Evidence | The failing-first tests below and the two use cases; each statement B1 to B14 maps to one |

## Where this meets the own-message page

The own-message page (`design/cases/own-message-shown-as-typed.md`) masks a chat message for every reader but its
sender. It calls the same `ops_pii.mask` and edits nothing in it. Typed values are masked when the message is read,
not when it is saved (`as_read` in `chat_frames.py`; nothing is stored differently), and whether the AI also gets
the masked text is the team setting `chatMaskTypedValuesForAi`, owned by that page (off by default, changed through
`settings.manage`, audited, no backfill of memory).

| Meeting point | Rule |
|---|---|
| `message-view.tsx` | This page changes the hidden-value wording in `AssistantMessage` (`:169`); the own-message page changes `UserMessage` (`:45-111`). Same file, different components; whichever merges second takes the other's lines |
| Which numbers another reader sees in a sender's message | This page decides: the read-time `mask` result is what another reader sees, so a case number stays readable and an IBAN or card under `memberId` is hidden (B10) for them. The sender reads what they typed, so nothing here applies to their own bubble |
| What the AI sees of typed values | With `chatMaskTypedValuesForAi` on, this page's rules (B1 to B14, and the phase 2 team words) decide which typed numbers the AI can still act on: a case number stays readable, a bank account number does not. With it off, the AI gets the typed text |
| Team record words (phase 2) | Applied at read, wherever `mask` runs for a reader other than the sender, and to the AI's copy when the setting is on; the sender's own bubble is never re-masked by them |
| Wording | The sender's note has two sentences, one per setting state: "Hidden from other people and logs" (setting off) and "Hidden from other people, logs and the AI" (setting on). Both are fixed sentences owned by the own-message page; neither takes a token word or the B13 wording |
| Row E34 of the roles page | Both pages edit it; each adds its own clauses and neither rewrites the other's. This page: a record name written with `#`, as a bare word or with a hyphen keeps its number (B2 to B5); a number after "bank account" or "account" in text is masked (B14); a member id of 8 to 17 plain digits stays masked and the IBAN and card checks apply to ids with letters (B9, B10); the sentence word for `[account]` is "(number hidden)" (B13); the run story, document read and task detail word a token through the helper (B12); phase 2 adds `recordNumberWords`, held by `settings.manage` in the Security team, applied to every reader but logs and a task view. The own-message page: a sender reads their own message as typed and every other reader reads it masked at read (`as_read`); `chatMaskTypedValuesForAi`, per team, off by default, held by `settings.manage`, audited, no memory backfill, and with it on the AI's copy of typed values is masked by the same rule, so "the model sees real values" gains that exception. The decided column gains 2026-12-19 for this page's clauses |
| Order | Pull request 711 (the CRM field fix) lands first; the own-message build inherits its rules and adds none |

## Non-functional

| Item | Target |
|---|---|
| Cost | Masking runs on every read and stream. One pattern is compiled per distinct word set and cached; the pathological-input guard at `test_pii_masking.py` (a long input under 0.1 s) is also run with 20 words |
| Streaming | `HOLD` stays 32; a team word longer than the hold is refused by the 24 letter limit |
| Retention | None; the setting is a policy value |
| Availability | A team's words that cannot be read fall back to the built-in four, which masks more, never less |

## Acceptance tests (failing first)

One test per failure mode, written by a different agent than the one that writes the code, committed red with the
output. Budget: a medium change, at most 10 new tests. This plan adds 3 new test functions (T4, T5, T6), 1 new case in
the console word test (T7), rows added to existing parametrised tests (T1 to T3) and 2 steps added to existing use cases
(T8, T9). T1 to T3 and T6 to T9 are phase 1; T4 and T5 are phase 2. Undo each fix and watch the named test fail
before it is kept.

| # | Proves | Test | Fails today with |
|---|---|---|---|
| T1 | B2, B4 | Rows added to `test_a_record_number_and_an_account_id_are_kept_in_every_shape_a_record_is_written` (`:180`): labels "Case #", "Ticket #"; key `case`; and, as a pin that the row reader and the text reader now agree, the text form `Case #00045120` (it passes today) | `[account]` where `00044817` is expected (the text row passes) |
| T2 | B6 | One row added to `test_a_personal_data_name_anywhere_in_a_row_wins_over_a_record_number_name` (`:233`): a `Case #` row with an SSN key is `[SSN]`. The custom-field rows (`Tax_ID__c`, `Account_Number__c`, `Bank_Account__c`, `Account__c`) are pull request 711's tests and are not repeated | Passes once B2 lands; proved by mutation (letting a record name win turns it red) |
| T3 | B5, B14 | Rows in the text-reader cases at `:74-103`: "case-00045120" kept; `bank account ACCT00123456789`, `bank account 001300000000ACMAA2` and `account ACCT00123456789` are `[account]` through `mask` and through `StreamMasker` cut inside "account"; `AccountId: 001300000000ACMAA2` and "the team account" stay as written. The B14 rows land on pull request 711 first | `case-[account]`; the B14 values show in full |
| T4 | B7, B8 (phase 2) | New: with `record_words={"claim", "loan"}`, `claimNumber: "2026123456"` kept; `loanAccountNumber` masked; `claimNumber: "123-45-6789"` is `[SSN]`; `policyNumber` masked; a call with no words keeps `claimNumber` masked; a stream cut after "claim" still keeps the number | `TypeError` on the keyword, then `[account]` |
| T5 | B7 (phase 2) | New, in the access package: saving `recordNumberWords` with `account`, `member` or `customer` is refused 400 `policy_value`; a 25th word and a 25 letter word are refused; a caller without `settings.manage` is refused | Setting absent |
| T6 | B9, B10, B11, D8 | New, pins the accepted residuals so a later change is a decision: `ticketNumber: "4155550134"` kept; under `memberId`, `GB82WEST12345698765432` is `[account]`, `4111111111111111` is `[card]`, and `GB00WEST12345698765432` (wrong check), `ACCT00123456789` and `003300000000ABCAA2` are readable (B10); "Cases 00045120 and 00045121" has the second masked; `order_id` of 16 digits is `[card]`; `{"id": 4417}` readable, `{"memberId": 123456789}` masked | Passes today, so it is proved by mutation: keeping digits under a plain id name turns the `memberId` row red; masking a plain 10 digit run under a record name turns the `ticketNumber` row red; keeping a second number after "and" turns the plural row red; letting a record name override the card shape turns the `order_id` row red |
| T7 | B13 | `masked-values.test.ts`: `[account]` in a sentence reads "(number hidden)"; the existing test that reads `PLACEHOLDERS` from the masker still passes | "(account number hidden)" |
| T8 | B12 | A step in the document read use case (`uc-224`, UI layer): a masked field draws "Hidden", its input is empty with the placeholder "Hidden", and saving without typing sends no value for it. Needs a seeded masked field (**unverified** that the seed has one) | Raw `[account]` in the cell and the input |
| T9 | B12 | A step in an existing run-story use case: the case facts draw "Hidden" for a token | Raw token |

The chat route needs no new proof: `uc-agents-6` already drives a case record through the real chat seam, and its fake
record gains one field (`Case_Number__c`) only if T1 passes first.

## Decisions

Owner decisions (3):

| # | Question, in plain words | Options | Recommendation |
|---|---|---|---|
| O1 | Which record words are readable before a team adds any? | (a) the four now: case, ticket, order, invoice; (b) add claim, incident, request, booking, reservation; (c) also policy and loan | (a). A policy or loan number is the customer's own contract number and reads as an account number; a team adds the words it uses through the setting, and nothing readable by default can be taken back |
| O2 | Should an account number that starts with letters (ACCT00123456789) stay readable in a member or customer id field? | (a) readable, pinned by a test; (b) masked under id names | Decided 2026-12-18: a lettered value under a member or customer id is masked only when it passes the IBAN shape and mod-97 check, or the card-number check. A Salesforce-id-shaped value and a lettered number such as `ACCT00123456789` stay readable, because the next step needs Contact ids (B10) |
| O3 | What should a hidden 8 to 17 digit number say inside a sentence? | (a) "(number hidden)"; (b) keep "(account number hidden)"; (c) "(hidden)" | (a). The token also covers a phone typed without separators, a loan id and a member id, and the text already says which kind where the masker knows it |

Decided here, for the reviewer to cut or change:

| # | Decision | Reason |
|---|---|---|
| D4 | Numbers under a plain id name stay masked from 8 digits; a number under 8 digits stays readable | Matches the text reader, uc-265 and the tests |
| D5 | The record words setting is additive, refuses personal data words, and a personal data name or a value shape always wins | A word cannot loosen the floor |
| D6 | The setting is read where a team is known; logs use the built-in four | Logs have no team |
| D7 | The setting's cell is `settings.manage` (Security team), not `workflows.manage` | Adding a word shows more numbers, so it follows the other loosening settings |
| D8 | A plain 10 digit run under a record name stays readable | The field names the record, the text reader does the same, and a phone typed into a case number field is rare; pinned by T6 |
| D9 | Lists and plurals stay masked | Keeping the second number after "and" would also keep a phone number written after a case number |
| D10 | 13 to 19 digit record numbers stay `[card]` | Fail-closed; a Luhn check is later |
| D11 | The custom-field marker, the Account lookup and the number-named fields are pull request 711's; this page does not rebuild them | One owner per rule; that branch lands first |
| D17 | A value under `Bank_Account__c` always masks, even when shaped as a CRM id | It is a field named for a number; decided 2026-12-18 and shipped in pull request 711 |
| D18 | A number right after "bank account" or "account" in free text is hidden, the same as with a colon or as a field (B14) | Decided 2026-12-19; the prose form leaked what the field form hides |
| D19 | A member id of 8 to 17 plain digits stays hidden; the IBAN and card checks apply to ids with letters | Decided 2026-12-19; a digit-only member id cannot be told apart from an account number |
| D12 | No mock | Nothing about the layout changes; the wording table above is the design |
| D13 | The console keeps one word map and one helper; no screen builds its own | One owner per fact |
| D14 | The earlier build is superseded and nothing is taken from it | See the judgement table |
| D15 | Superseded by pull request 711: a lookup keeps only a valid checksummed Salesforce id, and a field named for a number always masks | The relationship-word list is no longer needed; the checksum and the number-name rule replace it |
| D16 | The setting is designed with phase 1 and built in phase 2 | A word list that differs between customers cannot be hard-coded (R-PM-21); phase 1 ships the fixed four as the default the setting later extends |

## Open questions

| # | Question | Who answers it |
|---|---|---|
| Q1 | Do the task page and case page draw raw tokens to a person without `reviews.decide`? A headless walk as a member who lacks that cell, at 1440 and 390, settles G11 | The walk that follows this design |
| Q2 | Can the policies screen draw and save a list value, and does `policy-default-label.ts` need a list label? | The console builder, first step of item 4 |
| Q3 | Which call sites read `aiStepsMaskPersonalData` today, and does every one pass a team? | The service builder, first step of item 4 |
| Q4 | Does the policy write record the old and new list in the audit entry? | The access builder |
| Q5 | Does the document read's edit mode ever receive a masked value (a decider sees real values; a run read follows the setting for deciders too)? | The console builder, with T8 |

## Review (fresh context)

Third design review, of this page at 539329fa2, against origin/develop at 72243ab0e and the CRM field fix (pull
request 711, head d0edb87ec, still open). Verdict: **approve** at f5fe1c6f1 (decided 2026-12-19, after blocking 1 and 2 were fixed: B14 with its rows in T3, and the meeting section). Earlier verdict at 539329fa2: changes. The page now builds on pull request 711 and the two
earlier reviews' blockers are cleared. What is left: one personal-data gap in text that breaks the first 2026-12-18
decision and the page's own promise, and a meeting section that contradicts the decided own-message design. The
`sign-in-token-renewal.md` page on the same branch is a different change and is not reviewed here.

Method: the masker on pull request 711's branch was loaded and each row below is its output. Console claims were read
from develop's code. No browser walk was made.

### Checked against the 2026-12-18 decisions

| Decision | Page | Verdict |
|---|---|---|
| Bank-account fields always mask | B3, D17; the Domain model row | Met for keys, rows, XML and text with a separator: `bankAccountId`, `bank_account_id`, `Bank_Account__c`, `Bank_Account__pc`, `ns__Bank_Account__c` and `Bank_Account_Number__c` holding `001300000000ACMAA2`, an IBAN or `AB12CD34` all give `[account]` (run). **Not met in prose with no separator**: `bank account ACCT00123456789` and `bank account 001300000000ACMAA2` are shown in full (run). See blocking 1 |
| A member id masks only when it passes the IBAN or card check | B10, O2, T6 | Met for lettered values (run: `GB82WEST12345698765432` gives `[account]`, `GB00…` readable, `4111111111111111` gives `[card]`, `ACCT00123456789` and `003300000000ABCAA2` readable). The page keeps B9 for digit-only values (`memberId: 123456789012` gives `[account]`), but the decision as written would make that value readable. See owner question 1 |
| Typed chat values are a team setting, off by default, changed through `settings.manage`, audited, no memory backfill | Only in "Where this meets the own-message page" | The setting belongs to the own-message page (`chatMaskTypedValuesForAi`), which records it correctly. This page's meeting section contradicts it. See blocking 2 |

### Blocking

1. **Text after "bank account" or a bare "account" leaks a lettered or Account-shaped number.** Rule: the first
   2026-12-18 decision, and the Pitch sentence "No account number appears on any screen". Code:
   `packages/ops_pii/src/ops_pii/__init__.py:146-147` (`_LABEL` needs `id`, `number`, `no` or `#` after `account`) and
   `:41-43` (`_TAIL` needs `\d{4,17}` then a word break, so `001300000000ACMAA2` and `ACCT…` never match). Run on pull
   request 711: `Account number ACCT00123456789` gives `[account]`; `bank account ACCT00123456789` is shown in full;
   `Bank account: 001300000000ACMAA2` gives `[account]`; `bank account 001300000000ACMAA2` is shown in full. A model
   reply such as "Your bank account ACCT00123456789 is on file" reaches every reader under the masking. Fix: add a
   phase 1 rule B14: in text, an id-shaped value holding a digit right after "bank account" or "account" is masked,
   with or without a separator, the same as `_LABELLED` does after "account number". It goes in the one text reader,
   item 1. Add the rows to T1 (now the B14 rows in T3). If
   the owner accepts the residual instead, the Pitch must name it.
2. **The meeting section contradicts the decided own-message design.** Rule: one owner per job, and the third
   2026-12-18 decision as recorded in `docs/design/cases/own-message-shown-as-typed.md` (branch
   `docs/design-own-message-as-typed`, 7b31aae8d, "Decisions" and rule 2). Three lines are wrong:
   - "Applied where the other reader's `content` is masked at write" (meeting table, "Team record words"). The
     own-message page masks at read (`as_read` in `chat_frames.py`, its rule 1: nothing is stored differently). Write
     "at read".
   - "The sender's note ... is a fixed sentence". There are two, one per setting state ("Hidden from other people and
     logs"; "Hidden from other people, logs and the AI"). Neither takes the B13 wording; say that.
   - Scope "Out: what a model sees (it reads real values within a turn, E34)" and Pitch "Out of scope ... what a model
     reads". With `chatMaskTypedValuesForAi` on, the kernel and memory extraction read `ops_pii.mask` output, so this
     page's B2 to B5 and the phase 2 words decide which typed numbers the AI can still act on (a case number stays
     usable, an account number does not). State that, and that a word added later does not unmask memories saved
     before it (the same no-backfill rule). Both pages edit E34 (`docs/architecture/roles-and-permissions.md:541`);
     name which clause each adds.

### Should

3. **G11 names no file.** Found: the task detail draws `review.proposal` raw at
   `apps/console/src/components/reviews/review-detail.tsx:114` and `:238`, and `ReplySection` at
   `apps/console/src/components/reviews/document-read.tsx:391`; neither file imports `@/lib/masked-values` (grep on
   develop finds it only in chat, `json-block.tsx` and `readable-value.tsx`). Put these in item 2's file list and in
   the UI mapping table, and drop "found by walk". Rule: `~/.claude/CLAUDE.md` UI rules (name the component per
   region); the earlier review's should item.
4. **Phase 2 does not say how the masker gets the install-wide list.** `Policy.live`
   (`packages/ops_access/src/ops_access/policies.py:44-46`) means a read of platform-service on each decision. Masking
   runs on every read and stream, so state `live` and how the call sites read the list (once per request, or a cache
   with a stated time to live), and add the cost to "Non-functional". Rule: Settings first (R-PM-21) asks when a change
   takes effect.
5. **T6 repeats pull request 711's tests.** `test_an_iban_under_a_member_id_key_is_masked` and
   `test_a_code_shaped_as_an_iban_that_fails_its_check_is_kept` (pull request 711,
   `services/agents-service/tests/unit/test_pii_masking.py`) already prove the IBAN rows. Keep in T6 only the rows
   that pull request does not hold: `ACCT00123456789` and `003300000000ABCAA2` readable, `4111111111111111` as
   `[card]`, digit-only `memberId` masked. Rule: `~/.claude/CLAUDE.md` Tests, "the same branch asserted twice".
6. **The end-to-end path for phase 1 is not named.** The page says `uc-agents-6` gains a field "only if T1 passes".
   Make it a required step: the fake case record in `uc-agents-6` gains a `{label: "Case #"}` row and a bare `case`
   key, read through the real chat seam (T11 below).

### Nice

7. A lower-case IBAN under `memberId` (`de89370400440532013000`) is readable on pull request 711 while the upper-case
   form is masked (run). Raise it on that pull request; this page needs no change.
8. Security row "or `canDecide` allows now" names no cell. Reword to the `reviews.decide` cell alone, as E34 does.

### Agreed decisions

O1 (a), O3 (a), D4 to D17 and the Settings table: agree. `recordNumberWords` held by `settings.manage` in the Security
team with `per_team` off fits the policy model (`policies.py:36-41`); the own-message setting is per team in the
acting team, which is right for a per-team switch, so the two loosening settings differ for a stated reason. Every
"who may" sentence names a cell.

### Findings no written rule covers

- Two masking pages edit E34 and `message-view.tsx` in parallel with no merge order beyond "whichever merges second".
  A rule for shared contract rows edited by two open designs would help.

### pm-design-check output

```
record-numbers-and-masking.md: 0 finding(s); no mock folder, (b) skipped
design-page-check: ok, 0 finding(s) on 1 page(s)
```

## Plan review

Verdict: **approve** (blocking 1 and 2 above are fixed at f5fe1c6f1; decided 2026-12-19). Every file:line named for develop was checked and holds:
`ops_pii/__init__.py:150` (`_words`), `:166` (`field_kind`), `:197` (`_RECORD_NAMES`), `:211-221`
(`_names_a_record_number`), `:297`, `:340`, `:474`, `:497` (`StreamMasker`); `run-story.tsx:66-73`;
`policies.py:28`, `:36-41`. The owners reused are right: one masker (`ops_pii`), one wording helper
(`apps/console/src/lib/masked-values.ts`), the generic policy route.

| PR | Contents | Ships alone with a visible result | Size |
|---|---|---|---|
| A | Phase 1 masker: items 1, 1b, B14; T1, T2, T3, T6, T11 | Yes: "Case #" rows readable in chat; "bank account ACCT…" hidden | S |
| B | Phase 1 console: items 2, 3 with the files from should 3; T7, T8, T9 | Yes: no raw bracket token on run story, document read or task | M |
| C | Phase 2 record words: item 4, docs item 7 | Yes: a claim number readable after a Security admin adds "claim" | L |

| Item | Verdict | User impact against cost |
|---|---|---|
| 1 name reader (`#`, bare word, hyphen) | Keep | Wrong-side record numbers break the next call; small change in one file |
| 1b member id pin | Keep, trimmed (should 5) | Locks a decided rule for an hour's work |
| 2 console helper on every screen | Keep | A raw `[account]` on a task confuses a Viewer; medium, and closes E34's promise |
| 3 "(number hidden)" | Keep, with PR B | One string |
| 4 record words setting | Keep, phase 2 | Lenders and insurers need claim and loan numbers; large, so it goes after A and B prove the rules |
| 5 hover line on "Hidden" | Defer | Helpful but no one is blocked; one string per cause and a new tooltip on several screens |
| 6 fields that always mask | Cut until a customer asks | Blocking 1 and pull request 711 close the known leaks; a second list setting costs as much as item 4 |
| 7 docs | Keep, per PR | Required |

## Acceptance criteria and tests

Failure modes first, then one test each. Budget: medium, at most 10 new tests; this plan holds 10 (T1 to T3 are rows in existing tests, T4 to T6 new test functions,
T7 a case in an existing test, T8, T9 and T11 steps in existing use cases).

| # | Failure mode | Layer | Use case | Given / When / Then | Revert to watch it fail |
|---|---|---|---|---|---|
| F1 | A "Case #" row is masked while the same text is kept | api | uc-agents-6 | T1. Given `{label: "Case #", value: "00044817"}` and key `case`, when `masked` runs, then both keep `00044817`, and the text `Case #00045120` still does | The `#` rule in `_words`: the row shows `[account]` |
| F2 | The new `#` rule lets a record name beat personal data | api | uc-265 | T2. Given a "Case #" row with an SSN key, when masked, then `[SSN]` | Let a record name win: `123-45-6789` shows |
| F3 | "case-00045120" is masked | api | uc-agents-6 | T3. Given the text, when `mask` runs, then it is kept | The hyphen separator: `case-[account]` |
| F4 | A later change silently loosens a member id or a record-number residual | api | uc-265 | T6. Pins: `memberId` `ACCT00123456789` and `003300000000ABCAA2` readable, `4111111111111111` `[card]`, `123456789012` `[account]`; `ticketNumber: "4155550134"` kept; plural second number masked; 16-digit `order_id` `[card]`; `{"id": 4417}` readable | Mutation per row, as the page lists |
| F5 | The sentence word still says "account number" | ui | uc-265 | T7. `[account]` in a sentence reads "(number hidden)"; the PLACEHOLDERS test still passes | `masked-values.ts:11` |
| F6 | A document read draws a token or sends it back | ui | uc-224 | T8. Given a seeded masked field, when a member opens the task at 1440 and 390, then the cell reads "Hidden", the input is empty with placeholder "Hidden", and saving untouched sends no value | Remove the helper import in `document-read.tsx` |
| F7 | Run story or task detail draws a raw token | ui | the run-story use case and uc-265 | T9. Given a run with a masked case fact and a task whose proposal holds `[account]`, when a member without `reviews.decide` opens each, then "Hidden" or "(number hidden)" shows and no `[` token | Remove the helper in `run-story.tsx` or `review-detail.tsx:238` |
| F8 | Prose after "bank account" leaks a lettered or Account-shaped number | api | uc-265 | T3 (B14 rows). Given `bank account ACCT00123456789`, `bank account 001300000000ACMAA2` and `account ACCT00123456789`, when `mask` and `StreamMasker` (cut inside "account") run, then each value is `[account]`, while `AccountId: 001300000000ACMAA2` and "the team account" stay as written | B14: the values show in full |
| F9 | Phase 2 word misapplied: unmasks a party id, reaches logs or a task view | api | new, phase 2 | T4 and T5 as the page states, plus: a task view read by a member without `reviews.decide` ignores the words | Pass words to the task view or to logs |
| F10 | Phase 1 rules hold in unit tests but not through the real chat seam | api (end to end) | uc-agents-6 | T11. Given the real agents-service with the scripted model and the fake case record holding a "Case #" row, a bare `case` key and a `Bank_Account__c` value, when a member reads the chat turn, then the case numbers are readable and the bank value is `[account]` | Revert item 1: the "Case #" value shows `[account]` |

End to end through the real services: T11 for phase 1 (with pull request 711's `uc-agents-7` for the CRM fields), and
T8 and T9 in the browser as an admin and a member at 1440 and 390.
