# Chat gives the conversation the screen, on a laptop and on a phone

Status: draft. Id: `uc-1014`. Service: `agents-service`. Layers: ui.

Short title: A person reads more of a chat at once, and on a phone finds its controls in the more menu

## Story

As a person using chat, I want one short bar above the conversation so that I can read more of it at once, and still
reach the agent, its knowledge, the thread settings, what it remembers and Share from my phone.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Chats with the advisor on a laptop, then on a phone |

## In this example

In this example we will open a chat with the advisor that answers from Retail products, measure the screen at 1280x800,
then use the same chat at 390 wide. It assumes the demo stack.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A person on a laptop sees one bar and a long stretch of conversation | ui | 1 | 1 |
| S2 | A person on a phone reaches every chat control from the more menu | ui | 2, 3, 5 | 3 |
| S3 | A person on a phone takes a knowledge base off the chat | ui | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| The demo stack | `make usecase-test UC=uc-1014 LAYER=ui` starts it |
| Sign-in as a builder | James Richardson, `j.richardson@harborpine.example` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James sends a message in the chat at 1280x800 | One bar, at most 48px, sits above the messages, and the messages take at least 75% of the screen height |
| 2 | He opens the chat at 390 wide and opens the more menu, then closes it | It offers the agent, the chosen knowledge, Thread settings, Memory and Share, and focus returns to the more button |
| 3 | He opens Thread settings and Memory from the menu and closes each, then picks Share | Each opens, closing it returns focus to the more button, and Share copies the chat link |
| 4 | He opens Knowledge from the menu and removes Retail products with its chip | The chat keeps no knowledge base after a reload, and the menu offers Add knowledge |
| 5 | He picks the agent in the menu | The agent's page opens |
| 6 | He opens a chat with a 190-character title at 1280, 1000 and 768 wide, moves keyboard focus to the cut title, then selects the knowledge button in the bar | At each width the button is whole inside the bar, nothing covers it, and it opens its list, and the focused title shows in full in a tooltip. Remove Retail products is whole in the window with nothing over it, in the bar at 1280, 1000 and 768, or in the Knowledge list where the chips are folded. With the side menu open at 768 the chips fold into the Knowledge list, which opens with focus on its search box and holds the remove button, and removing the base there leaves focus on the search box |
| 7 | On a new chat he presses Cmd/Ctrl+K from the message box, then Escape | The search opens, and closing it returns focus to the message box |
| 8 | He deletes the chat he has open | A new chat opens and no request answers 404 |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `agents-service/scripts/test-uc-1014-ui.mjs` | written, not run |

## Non-vacuous check

Step 1 fails when a second header row comes back: it counts the bars above the messages and measures how far down the
messages start. With a site header and a chat header there are two bars and the messages start below 100px. Not yet seen
failing: the script has not been run.

Step 6 was tried on its own against the console on mock data, before and after the header change. Before it, the
remove button was cut off at 1280, 1000 and 768 and the focused title showed no tooltip.
