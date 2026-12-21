# Keep a risk register

Status: current.

<!-- new-page-reason: no guide page covered AI Risk; the only mention was one row on what's built today -->

If your team tracks the risks of its AI projects, you can keep each project's risk register in Ops AI and have its
reviews decided in the Reviews queue. This guide shows you how to record, rate and close risks, and how a privacy,
vendor or sign-off review reaches the person who decides it.

Your team admin holds AI Risk's permission. A custom role can carry it too, but viewers and builders do not have it.
The area appears once your install turns it on, and it keeps what you record only when the install uses saved data.
On an install that shows sample data, adding a risk is refused with `sample_source`.

## The plan

<!-- site: steps -->
1. **Add a risk** to a project, rated for likelihood and impact.
2. **Rate what is left** after the mitigation, then close the risk when it no longer applies.
3. **Send the intake.** Its answers decide which reviews the project needs.
4. **Decide each review** in **Reviews**. The project's status follows the decisions.

## Add a risk

In the console, open the project from **AI Risk**, choose the **Risks** tab, then **Add risk**. The steps below use
the CLI; the SDK and API take the same fields.

Each risk is rated 1 to 5 for likelihood and 1 to 5 for impact. The score is the two multiplied together.

```bash
opsai risk register add rp_loanletters01 "Letters quote a rate the customer was not offered" \
  --category accuracy --likelihood 3 --impact 5 --cause "The model reads an old rate sheet"
```

```text
Added re_7k2m9q4w1x3z  Letters quote a rate the customer was not offered  15  high  open  revision 1
```

| Score | Band |
|---|---|
| 15 to 25 | high |
| 5 to 14 | medium |
| 1 to 4 | low |

The id is what makes an add safe to repeat. Pass `--id` with an id of your own (`re_` and 12 lowercase letters or
digits), and sending the same add again returns the saved risk instead of adding a second one. Different values under
an id that is already saved are refused with `already_created`. Without `--id`, the command makes a new id each time.

Adding a risk to an approved project moves the project back to **Changes needed**.

To see the register, run `opsai risk register list <project>`. It shows every risk, open and closed, with its revision.
Your teammates see the same register, because it is stored on the server.

## Rate what is left

Once a mitigation is in place, record the residual rating. The band then follows the residual score.

```bash
opsai risk register edit rp_loanletters01 re_7k2m9q4w1x3z --revision 1 --residual-likelihood 1 --residual-impact 4
```

Every edit names the revision you last read. If a teammate saved a change after you read the register, your edit is
refused with `stale_revision`, so you never overwrite their change without seeing it. List the register again and repeat
your edit on the new revision.

When the risk no longer applies, close it. A closed risk stays in the register, marked closed.

```bash
opsai risk register close rp_loanletters01 re_7k2m9q4w1x3z --revision 2
```

## Send the intake

The intake asks five questions about the project. Two of the answers add reviews:

| Answer | Review it adds |
|---|---|
| The project uses personal data: yes | Privacy review |
| The project uses a vendor's model: yes | Vendor review |

When you send the project for sign-off, a sign-off review is added as well. Each review waits in **Reviews** with its
own id, and the project shows **In review** while any review is waiting.

## Decide a review

Open **Reviews**, pick the AI Risk item and approve or reject it. Ops AI records the decision against the project as you,
the person who decided.

| After the decisions | The project shows |
|---|---|
| Any review rejected | Changes needed |
| Any review still waiting | In review |
| The latest sign-off approved and none waiting | Approved |

When you send a project in **Changes needed** for sign-off again, each rejected privacy or vendor review is asked again
under a new id. The old one is marked **Asked again** on the project's assessment.

Some decisions are refused, and the review is asked again under a new id so that someone else can decide it:

| Refusal | When |
|---|---|
| `decider_lacks_risk` | The person who decided does not hold AI Risk's permission |
| `asker_may_not_decide` | The person who asked for the review decided it, and they cannot decide approvals |
| `decider_unknown` | The person who decided is no longer an active member of the workspace |

## Decide again

If AI Risk does not answer when you decide, Ops AI tries twice more over a few seconds. If it still has no answer, the
item tells you the decision was not recorded and asks you to decide again. Your decision is not lost: deciding again
sends it once more.

## Reviews saved before review ids

An install upgraded from a version without review ids may hold reviews that never reached **Reviews**. When AI Risk
starts, it gives each waiting review on a project's latest intake an id and sends it to **Reviews**. Reviews still
waiting on an older intake end, because the latest intake replaces them. This runs once per intake, so restarting the
service, or starting two copies of it together, sends each review only once.

## From the SDK

The Python SDK exposes the same calls as `risk_register`, `risk_add_entry`, `risk_edit_entry` and `risk_close_entry`.
An edit from an old revision raises `Conflict` with the code `stale_revision`.

```python
from ops_ai import OpsAI
from ops_ai.errors import Conflict

with OpsAI.sign_in(email, password) as ops:
    risk = ops.raw.platform
    saved = risk.risk_add_entry("rp_loanletters01", {
        "id": "re_7k2m9q4w1x3z", "title": "Letters quote a rate the customer was not offered",
        "category": "accuracy", "origin": "internal", "likelihood": 3, "impact": 5,
    })
    try:
        risk.risk_edit_entry("rp_loanletters01", saved["id"], {"revision": saved["revision"], "residualLikelihood": 1, "residualImpact": 4})
    except Conflict as e:
        print(e.code)  # stale_revision: read the register again
```

## Limits

| Limit | Value |
|---|---|
| Likelihood, impact and residual ratings | 1 to 5 |
| Risk origin | `internal` or `third_party` |
| Who reads and changes the register | People who hold AI Risk's permission |
| The console | A saved project's **Risks** tab lists its register and lets you add, change and close risks; reviews and their status show on its assessment |
