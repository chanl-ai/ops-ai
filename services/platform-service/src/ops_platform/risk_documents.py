"""The documents a saved risk project must file, and where each stands, from records the area already keeps.

One fixed catalogue: every project files the first group; the personal data, vendor and AI groups are added by the
project's facts (the newest intake's `personalData` and `vendorModel` answers, the project's `uses_ai`). No table
holds a document: a status is read from the review or draft that stands for it, and a document with nothing behind
it is `not_started`. The hub's document counts and the documents route both read `checklist`, so they cannot differ.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from ops_service_kit.http import JsonValue, Out

DocumentStatus = Literal["approved", "in_review", "drafting", "rejected", "not_started"]
GroupKey = Literal["every_project", "personal_data", "vendor", "ai"]


class RequiredDocument(Out):
    key: str
    short: str | None
    title: str
    owner_team: str
    status: DocumentStatus


class RequiredDocumentGroup(Out):
    key: GroupKey
    # The words on screen, the same ones the hub's documentGroups use.
    trigger: str
    documents: list[RequiredDocument]


class RequiredDocuments(Out):
    groups: list[RequiredDocumentGroup]
    approved: int
    required: int
    in_review: int
    drafting: int


# (key, short name, title, owner team); keys are stable, titles are the words on screen.
_CATALOGUE: tuple[tuple[GroupKey, str, tuple[tuple[str, str | None, str, str], ...]], ...] = (
    ("every_project", "Every project", (
        ("cra", "CRA", "Control risk assessment", "Operational risk"),
        ("bia", "BIA", "Business impact analysis", "Business continuity"),
        ("tra", "TRA", "Technology risk assessment", "Technology risk"),
        ("threat-model", None, "Threat model", "Security architecture"),
        ("security-review", None, "Security architecture review", "Enterprise architecture"),
        ("data-classification", None, "Data classification", "Data office"),
        ("regulatory", None, "Regulatory compliance assessment", "Compliance"),
        ("conduct", None, "Conduct and fair treatment review", "Compliance"),
        ("accessibility", None, "Accessibility assessment", "Digital accessibility"),
        ("fraud", None, "Fraud risk assessment", "Fraud risk"),
        ("aml", None, "AML new technology assessment", "AML compliance"),
        ("change-release", None, "Change and release risk", "IT change management"),
        ("pir", "PIR", "Post-implementation review", "Project team"),
    )),
    ("personal_data", "Personal data", (
        ("pia", "PIA", "Privacy impact assessment", "Privacy office"),
        ("dia", "DIA", "Data impact assessment", "Data office"),
        ("retention", None, "Records retention review", "Records management"),
        ("cross-border", None, "Cross-border data transfer", "Privacy office"),
    )),
    ("vendor", "Vendor and cloud", (
        ("tpra", "TPRA", "Third party risk assessment", "Third party risk"),
        ("cloud", None, "Cloud risk assessment", "Technology risk"),
        ("legal", None, "Legal and contract review", "Legal"),
    )),
    ("ai", "AI and models", (
        ("mra", "MRA", "Model risk assessment", "Model risk management"),
        ("aia", "AIA", "AI impact assessment", "AI risk"),
        ("model-validation", None, "Model validation", "Model validation"),
        ("bias", None, "Bias and fairness testing", "AI risk"),
        ("monitoring", None, "Model monitoring plan", "Model owner"),
        ("genai-use", None, "GenAI acceptable use check", "AI risk"),
    )),
)  # fmt: skip

# The review kind whose newest status stands for a document.
_BY_REVIEW = {"pia": "privacy", "tpra": "vendor"}
_REVIEW_STATUS: dict[str, DocumentStatus] = {
    "waiting": "in_review",
    "approved": "approved",
    "rejected": "rejected",
}


def _review_status(reviews: Sequence[Mapping[str, JsonValue]], kind: str) -> DocumentStatus:
    # Reviews are appended in order, so the last of a kind is its current state.
    for r in reversed(reviews):
        if r.get("kind") == kind:
            return _REVIEW_STATUS.get(str(r.get("status")), "not_started")
    return "not_started"


def _assessment_status(*, approved: bool, sign_off_waiting: bool, has_draft: bool) -> DocumentStatus:
    if approved:
        return "approved"
    if sign_off_waiting:
        return "in_review"
    return "drafting" if has_draft else "not_started"


def checklist(
    *,
    uses_ai: bool,
    answers: Mapping[str, JsonValue] | None,
    reviews: Sequence[Mapping[str, JsonValue]],
    approved: bool,
    sign_off_waiting: bool,
    has_draft: bool,
) -> RequiredDocuments:
    """The groups a project needs and each document's status. `answers` is the newest intake's, None before one."""
    given = answers or {}
    needed: dict[GroupKey, bool] = {
        "every_project": True,
        "personal_data": given.get("personalData") == "yes",
        "vendor": given.get("vendorModel") == "yes",
        "ai": uses_ai,
    }
    groups: list[RequiredDocumentGroup] = []
    for group, trigger, docs in _CATALOGUE:
        if not needed[group]:
            continue
        rows: list[RequiredDocument] = []
        for key, short, title, owner in docs:
            if key in _BY_REVIEW:
                status = _review_status(reviews, _BY_REVIEW[key])
            elif key == "aia":
                status = _assessment_status(approved=approved, sign_off_waiting=sign_off_waiting, has_draft=has_draft)
            else:
                status = "not_started"
            rows.append(RequiredDocument(key=key, short=short, title=title, owner_team=owner, status=status))
        groups.append(RequiredDocumentGroup(key=group, trigger=trigger, documents=rows))
    every = [d for g in groups for d in g.documents]
    return RequiredDocuments(
        groups=groups,
        approved=sum(d.status == "approved" for d in every),
        required=len(every),
        in_review=sum(d.status == "in_review" for d in every),
        drafting=sum(d.status == "drafting" for d in every),
    )
