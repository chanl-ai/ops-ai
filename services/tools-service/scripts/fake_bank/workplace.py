"""The advisor's calendar and mail, for the client meeting prep demo: which meeting is next, who it is with, and what
the client wrote before it.

Its own small API with its own OpenAPI document at /workplace/openapi.json, mounted on the fake bank, so importing it
makes a separate tool module. It checks the bank's X-Api-Key, so the secret a team already holds for the bank works.
Meeting and mail days are counted in working days from today, so "my next meeting" finds the same meeting whenever
the demo runs and none lands on a weekend. CRM facts stay in Salesforce and holdings in the wealth system; this system
holds only what an advisor's mailbox would.
"""

from __future__ import annotations

import datetime as dt
import os
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Security
from fastapi import Path as PathParam
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

KEY = os.environ.get("FAKE_BANK_KEY", "dev-bank-key")
PUBLIC_URL = os.environ.get("FAKE_BANK_PUBLIC_URL", "https://api.bank.test")
app = FastAPI(
    title="Harbor & Pine Calendar and Mail",
    version="1.0.0",
    servers=[{"url": f"{PUBLIC_URL}/workplace"}],
    root_path_in_servers=False,
)
KEY_HEADER = APIKeyHeader(name="X-Api-Key", scheme_name="bank_api_key", auto_error=False)


def api_key(x_api_key: Annotated[str | None, Security(KEY_HEADER)] = None) -> None:
    if x_api_key != KEY:
        raise HTTPException(401, "missing or wrong X-Api-Key")


class Meeting(BaseModel):
    id: str
    subject: str
    start: str
    end: str
    location: str
    attendees: list[str]
    client: str | None
    notes: str


class Message(BaseModel):
    id: str
    sender: str
    received: str
    subject: str
    preview: str
    body: str


# (id, working days from today, start hour, minutes, subject, location, attendees, client, notes)
_MEETINGS = [
    (
        "MTG-501",
        1,
        10,
        60,
        "Annual review: Okafor Family Trust",
        "Harbor & Pine, Meeting room 3",
        ["Grace Okafor", "Daniel Okafor", "James Richardson"],
        "Okafor Family Trust",
        "Annual review. Grace asked to cover education saving and the beneficiary change.",
    ),
    (
        "MTG-502",
        1,
        14,
        30,
        "Check-in: Arun Rajendran",
        "Video call",
        ["Arun Rajendran", "James Richardson"],
        "Rajendran, Arun",
        "Quarterly check-in.",
    ),
    (
        "MTG-503",
        3,
        9,
        45,
        "Planning session: Whitfield Household",
        "Harbor & Pine, Meeting room 1",
        ["Helen Whitfield", "James Richardson"],
        "Whitfield Household",
        "Retirement income plan.",
    ),
    ("MTG-490", -2, 11, 30, "Team stand-up", "Harbor & Pine, Desk area", ["Advisory team"], None, "Weekly."),
]

# (id, working days ago, sender, subject, body)
_MAIL = [
    (
        "MSG-7731",
        2,
        "Grace Okafor",
        "Before our review",
        "Hi James, before our review could we talk about saving for the children's education? Lena starts university "
        "in three years and Sam in six. Also, the beneficiary update on the trust account is still pending on our "
        "side. Thanks, Grace",
    ),
    (
        "MSG-7702",
        9,
        "Arun Rajendran",
        "Moving some cash",
        "Hi James, I'd like to move about 20,000 from savings into the growth portfolio. Can we discuss? Arun",
    ),
    (
        "MSG-7655",
        20,
        "Operations",
        "Risk profile refreshes due",
        "Reminder: risk profiles older than 12 months must be refreshed before the client's next review.",
    ),
]


def _today() -> dt.date:
    # UTC, the date agents are told it is: a local date puts "tomorrow" a day early after midnight UTC.
    return dt.datetime.now(dt.UTC).date()


def _at(workdays: int, hour: int, minutes: int = 0) -> dt.datetime:
    """The time `workdays` working days from today (negative for past days), skipping Saturdays and Sundays."""
    day = _today()
    step = 1 if workdays >= 0 else -1
    left = abs(workdays)
    while left:
        day += dt.timedelta(days=step)
        if day.weekday() < 5:
            left -= 1
    return dt.datetime(day.year, day.month, day.day, hour, minutes)


def meetings() -> list[Meeting]:
    rows: list[Meeting] = []
    for mid, days, hour, length, subject, where, who, client, notes in _MEETINGS:
        start = _at(days, hour)
        rows.append(
            Meeting(
                id=mid,
                subject=subject,
                start=start.isoformat(timespec="minutes"),
                end=(start + dt.timedelta(minutes=length)).isoformat(timespec="minutes"),
                location=where,
                attendees=who,
                client=client,
                notes=notes,
            )
        )
    return sorted(rows, key=lambda m: m.start)


def mail() -> list[Message]:
    return [
        Message(
            id=mid,
            sender=sender,
            received=_at(-ago, 8, 15).isoformat(timespec="minutes"),
            subject=subject,
            preview=body[:90],
            body=body,
        )
        for mid, ago, sender, subject, body in _MAIL
    ]


@app.get(
    "/meetings",
    operation_id="list_meetings",
    summary="The advisor's meetings between two dates (YYYY-MM-DD, inclusive), with attendees and the client",
    dependencies=[Depends(api_key)],
    responses={200: {"description": "Rows", "x-ops-shape": "rows"}},
)
def list_meetings(
    start: Annotated[dt.date, Query(description="First day, such as tomorrow's date")],
    end: Annotated[dt.date | None, Query(description="Last day; the first day when left out")] = None,
) -> list[Meeting]:
    last = end or start
    return [m for m in meetings() if start <= dt.date.fromisoformat(m.start[:10]) <= last]


@app.get(
    "/meetings/{meeting_id}",
    operation_id="get_meeting",
    summary="One meeting with its attendees, the client it is for and its notes",
    dependencies=[Depends(api_key)],
    responses={200: {"description": "One record", "x-ops-shape": "record"}},
)
def get_meeting(meeting_id: Annotated[str, PathParam(description="The meeting id, such as MTG-501")]) -> Meeting:
    found = next((m for m in meetings() if m.id == meeting_id), None)
    if found is None:
        raise HTTPException(404, "no such meeting")
    return found


@app.get(
    "/messages",
    operation_id="search_mail",
    summary="Emails in the advisor's inbox whose sender, subject or text mention the words, newest first",
    dependencies=[Depends(api_key)],
    responses={200: {"description": "Rows", "x-ops-shape": "rows"}},
)
def search_mail(query: Annotated[str, Query(description="A name or words, such as Okafor")]) -> list[Message]:
    # Any word of three letters or more matches, as an inbox search does: "Okafor Family Trust" finds Grace Okafor's
    # email though no message holds that whole phrase.
    words = [w for w in query.lower().split() if len(w) >= 3]
    return [m for m in mail() if any(w in f"{m.sender} {m.subject} {m.body}".lower() for w in words)]
