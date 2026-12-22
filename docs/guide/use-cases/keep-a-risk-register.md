# Keep a risk register

Status: current.

<!-- new-page-reason: no guide page covered AI Risk; the only mention was one row on what's built today -->

If your team tracks the risks of its AI projects, you can keep each project's risk register in Ops AI and have its
reviews decided in the Reviews queue. This guide shows you how to record, rate and close risks, and how a privacy,
vendor or sign-off review reaches the person who decides it.

Only the Admin role holds AI Risk's permission by default. Your admin can give it to another role, such as Reviewer,
in the roles grid under **Governance › Access › Roles**.
The area appears once your install turns it on, and it keeps what you record only when the install uses saved data.
On an install that shows sample data, adding a risk is refused with `sample_source`.

## The plan

<!-- site: steps -->
1. **Add a risk** to a project, rated for likelihood and impact.
2. **Rate what is left** after the mitigation, then close the risk when it no longer applies.
3. **Send the intake.** Its answers decide which reviews the project needs.
4. **Send the project for sign-off.**
5. **Decide each review** in **Reviews**. The project's status follows the decisions.

## Add a risk

In the console, open the project from **AI Risk**, choose the **Risks** tab, then **Add risk**. The same tab lists the
register and lets you change and close risks, and the project's assessment shows its reviews and their status. The
steps below use the CLI; the SDK and API take the same fields.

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

The id is what makes an add safe to repeat. Pass `--id` with an id of your own that starts with `re_`, such as
`re_7k2m9q4w1x3z`, and sending the same add again returns the saved risk instead of adding a second one. Different values under
an id that is already saved are refused with `already_created`. Without `--id`, the command makes a new id each time.

Adding, changing or closing a risk on an approved project moves the project back to **Changes needed**.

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

The intake asks five questions about the project. Every flag is required; a missing one sends nothing.

```bash
opsai risk assess rp_loanletters01 --decides customers --personal-data yes --acts-on-output checked_first \
  --vendor-model yes --reach up_to_10000
```

```text
rp_loanletters01: 7 points, high; privacy review waiting, vendor review waiting
```

| Flag | Answers |
|---|---|
| `--decides` | `internal`, `customers`, `person` |
| `--personal-data` | `no`, `not_sure`, `yes` |
| `--acts-on-output` | `advice`, `checked_first`, `unchecked` |
| `--vendor-model` | `no`, `yes` |
| `--reach` | `under_100`, `up_to_10000`, `over_10000` |

Two of the answers add reviews:

| Answer | Review it adds |
|---|---|
| `--personal-data yes` | Privacy review |
| `--vendor-model yes` | Vendor review |

`--personal-data not_sure` adds no review. To see the latest intake again, run `opsai risk assess <project> --show`.

## Send for sign-off

The CLI has no sign-off command yet, and the console has no button for it. Send the project from the SDK, with an id
of your own that starts with `rr_`. Sending the same id again opens no second review.

```python
from ops_ai import OpsAI

with OpsAI.sign_in(email, password) as ops:
    project = ops.raw.platform.risk_request_sign_off("rp_loanletters01", {"id": "rr_loanletters01_signoff1"})
    print(project["status"])  # in_review
```

A sign-off review is added to the project's latest intake. Each review waits in **Reviews** with its own id, and the
project shows **In review** while any review is waiting.

| Refusal | When |
|---|---|
| `no_assessment` | The project has no intake yet |
| `sign_off_waiting` | A sign-off is already waiting |
| `already_approved` | The project is approved; change a risk or send the intake again first |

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

The item may read: "Couldn't record the decision in AI Risk because it did not answer. Decide again to try once
more." Ops AI already tried twice more over a few seconds before showing it. Your decision is not lost: deciding again
sends it once more.

After an upgrade, waiting reviews from a project's latest intake appear in **Reviews** once; older ones end.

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
| Residual likelihood and residual impact | Set both or neither |
| Risk id | `re_` followed by up to 60 letters, digits, `-` or `_` |
| Sign-off id | `rr_` followed by up to 60 letters, digits, `-` or `_` |
| Risk origin | `internal` or `third_party` |
| Who reads and changes the register | People who hold AI Risk's permission |
