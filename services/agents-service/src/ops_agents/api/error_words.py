"""A failed tool call in words, before the model sees it: what happened, the next step, and whether to try again.

The tool port wraps the gateway's executor with `WordedTools`. A failed outcome keeps its code on the call record and
the call log (`output`); only what the model reads (`for_model`) becomes `{"error": {what, next, retryable}}`, so a
reply never echoes CONNECTION_NOT_LINKED or RATE_LIMITED. A call that got no answer is worded by what the tool is:
a read is one to try again, and any other tool, or one not known, is a change to check first (`unanswered`).
`ReplyTools` is the port of an agent's reply, where a call tools-service never answers is a failed outcome too; under
`WordedTools` it raises.
An outcome that already carries a line for the model (the Connect card's, activities/gateway.py CARD_LINES) is left
as it is. Each entry names its code in the one error model (ops_contracts.errors.CODES), and `retryable` is read from
that table, so the two cannot disagree.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, cast

from ops_agent_kernel.ports import ToolExecutor, ToolOutcome
from ops_contracts.errors import code_of
from ops_engine.journal import PLUGIN_MAY_HAVE_SENT, definitely_not_done, sent_and_unanswered
from ops_identity import ServiceUnreachable
from ops_service_kit.http import Json


@dataclass(frozen=True)
class Words:
    what: str
    next: str
    # The error model's code (ops_contracts.errors.CODES), which alone says whether trying again helps.
    code: str
    # Whether the same lookup may work if it is sent again at once, in the same reply. Narrower than `retryable`, which
    # is also true of a failure that first needs a person or some time.
    may_pass: bool = False

    @property
    def retryable(self) -> bool:
        return code_of(self.code).retryable


_SIGN_IN_AGAIN = Words(
    "{app} needs you to sign in again", "Sign in to {app} from Connectors, then ask again", "sign_in_needed"
)
_UNREACHABLE = Words(
    "{app} could not be reached", "Try again shortly; if it keeps happening, ask an admin", "app_unavailable", True
)
_FAILED = Words("{app} returned an error", "Try again; if it keeps happening, ask an admin", "tool_failed", True)
_NOT_SET_UP = Words("{app} is not set up for this team yet", "Ask an admin to set it up", "app_not_set_up")
_TIMED_OUT = Words("{app} did not answer in time", "Try again shortly", "app_timed_out", True)
_NO_ACCESS = Words("You do not have access to this in {app}", "Ask an admin for access", "forbidden")
_BAD_INPUT = Words(
    "{app} did not accept the request as it was asked", "Try again with different values", "input_invalid"
)
_LOST = Words("The answer from {app} was lost", "Check {app} before trying again", "write_uncertain")
# tools-service gave no answer to a call (a time-out or a dropped connection).
UNANSWERED = "CALL_UNANSWERED"
_NOT_FOUND = Words("{app} has nothing by that name or id", "Check the name or id and ask again", "unknown_reference")
_REFUSED_HOST = Words("This install may not reach {app}'s address", "Ask an admin to allow it", "forbidden")

# By the gateway's and the tools' refusal codes (tools-service); codes are compared in capitals.
WORDS: dict[str, Words] = {
    "CONNECTION_NOT_LINKED": Words(
        "{app} needs your sign-in", "Press Connect on the card shown, then ask again", "sign_in_needed"
    ),
    "NOT_SIGNED_IN": _SIGN_IN_AGAIN,
    "SIGN_IN_NOT_FOUND": _SIGN_IN_AGAIN,
    "SIGN_IN_REFUSED": _SIGN_IN_AGAIN,
    "AUTH_EXPIRED": _SIGN_IN_AGAIN,
    "CONNECTION_REVOKED": _SIGN_IN_AGAIN,
    "AUTH_FAILED": Words("{app} did not accept the sign-in", "Ask an admin to check the app's sign-in", "forbidden"),
    "RATE_LIMITED": Words("{app} is busy and asked for fewer calls", "Try again in a minute", "rate_limited"),
    "FORBIDDEN": _NO_ACCESS,
    "CONNECTION_OUT_OF_SCOPE": _NO_ACCESS,
    "NOT_FOUND": _NOT_FOUND,
    "ACCOUNT_NOT_FOUND": _NOT_FOUND,
    "TIMEOUT": _TIMED_OUT,
    "UPSTREAM_TIMEOUT": _TIMED_OUT,
    "CONNECT_TIMEOUT": _TIMED_OUT,
    "POOL_TIMEOUT": _TIMED_OUT,
    "UPSTREAM_UNREACHABLE": _UNREACHABLE,
    "CONNECT_FAILED": _UNREACHABLE,
    "UNAVAILABLE": _UNREACHABLE,
    "TLS_FAILED": _UNREACHABLE,
    "UPSTREAM_ERROR": _FAILED,
    "UPSTREAM_STATUS": _FAILED,
    "PLUGIN_FAILED": _FAILED,
    "TOOL_ERROR": _FAILED,
    "CALL_FAILED": _FAILED,
    "ANSWER_UNREADABLE": Words(
        "{app} answered in a form that could not be read", "Try again; then ask an admin", "tool_failed"
    ),
    "EGRESS_DENIED": _REFUSED_HOST,
    "CONNECTION_HOST_MISMATCH": _REFUSED_HOST,
    "INVALID_INPUT": _BAD_INPUT,
    "INVALID_ARGUMENTS": _BAD_INPUT,
    "CONNECTION_NOT_SET": _NOT_SET_UP,
    "CONNECTION_MISSING": _NOT_SET_UP,
    "SECRET_MISSING": _NOT_SET_UP,
    "SECRET_UNAVAILABLE": _NOT_SET_UP,
    "PLUGIN_DISABLED": _NOT_SET_UP,
    "APP_OFF_FOR_TEAM": Words("{app} is off for this team", "Ask a team admin to turn it on", "app_not_set_up"),
    "ACCOUNT_CHOICE_NEEDED": Words(
        "Two of your {app} accounts fit", "Pick one on the card shown, then ask again", "sign_in_needed"
    ),
    "TOOL_NOT_ADDED": _NOT_SET_UP,
    "ACCOUNT_NOT_YOURS": Words(
        "That {app} account is another person's own", "Use your own account or one the team shares", "forbidden"
    ),
    "SANDBOX_REQUIRED": Words("A test run needs a test account of {app}", "Ask an admin to add one", "app_not_set_up"),
    "PACKAGE_MISSING": Words(
        "{app} is not installed in the account this uses", "Ask an admin to install it there", "app_not_set_up"
    ),
    "RESPONSE_TOO_LARGE": Words(
        "{app} sent back more than can be read", "Try again for less at once, such as fewer items", "input_invalid"
    ),
    "SERVICE_UNAVAILABLE": _UNREACHABLE,
    "WRITE_IN_PROGRESS": Words(
        "The same change is already running in {app}", "Wait a moment, then check", "write_uncertain"
    ),
    UNANSWERED: _TIMED_OUT,
    "CALL_LOST": _LOST,
    "CALL_ABANDONED": _LOST,
}
# A code nobody worded: nothing says whether the call ran, or that the same call could work.
UNKNOWN = Words("The call to {app} failed", "Ask an admin to look into it", "internal_error")
# The platform's own tools, named as the console names their areas.
APPS = {
    "search_knowledge": "the knowledge bases",
    "read_file": "Files",
    "read_document": "Documents",
    "create_document": "Files",
    "view_document": "Files",
    "edit_document": "Files",
    "find_templates": "Files",
    "save_as_template": "Files",
    "draft_agent": "Agents",
    "invite_people": "Members",
}
# A code the person must never read: upper case joined by underscores. A field name (account_id) is kept, so the model
# can fix the argument it names.
_CODE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")


def _object(value: Any) -> Json | None:
    return cast(Json, value) if isinstance(value, dict) else None


def _error(output: Any) -> Json:
    """The innermost error object of a failed outcome: the gateway's envelope may nest it once more."""
    err = _object((_object(output) or {}).get("error")) or {}
    return _object(err.get("error")) or err


def app_name(tool: str, details: Json, app: str | None = None) -> str:
    """The app as a person knows it: named by the error, else one of the platform's own, else `app`, the name the tool
    list has for it."""
    named = details.get("app") or details.get("appName") or details.get("connection")
    if named:
        return str(named)
    if tool in APPS:
        return APPS[tool]
    if app:
        return app
    # A plugin tool is named after its app first (salesforce_query).
    return tool.split("_", 1)[0].capitalize() if "_" in tool else tool.capitalize()


def plain(text: str) -> str | None:
    """`text` when a person could read it as it is: no code in it; None otherwise."""
    text = text.strip()
    return text if text and _CODE.search(text) is None else None


def _said(output: Any) -> str | None:
    """The failure as text, when the outcome is a sentence rather than an error object."""
    if isinstance(output, str):
        return output
    inner = (_object(output) or {}).get("error")
    return inner if isinstance(inner, str) else None


def unanswered(err: Json) -> bool:
    """Whether the call was sent and nothing says what it did. The workflow engine owns the rule for an app's errors
    (ops_engine.journal); the codes added are this service's own, a plugin's time-out, an answer too large to read and
    a service of ours that gave none. A failure the gateway puts on our side (`side`) was never sent, whatever its
    code."""
    if err.get("side") == "ours":
        return False
    code = err.get("code")
    ours = (UNANSWERED, "TIMEOUT", "RESPONSE_TOO_LARGE", "SERVICE_UNAVAILABLE")
    return sent_and_unanswered(err) or code in PLUGIN_MAY_HAVE_SENT or code in ours


def refused(err: Json) -> bool:
    """Whether the app answered that it will not do the call (a 4xx but 408), so the same lookup gets the same answer.
    The gateway gives such an answer the code of an app that broke; the workflow engine owns the rule by its status."""
    return err.get("code") == "UPSTREAM_ERROR" and definitely_not_done(err)


def words_of(output: Any, *, change: bool = False) -> Words | None:
    """The entry for a failed call's outcome; None when the failure is already plain words."""
    err = _error(output)
    code = str(err.get("code") or "").upper()
    if not code:
        text = _said(output) if not err else str(err.get("message") or "")
        if text and plain(text):
            return None
        code = next((m.group(0) for m in _CODE.finditer(text or "") if m.group(0) in WORDS), "")
    return _LOST if change and unanswered({**err, "code": code}) else WORDS.get(code, UNKNOWN)


def worded(tool: str, output: Any, *, change: bool = False, app: str | None = None) -> Json | None:
    """What the model reads for a failed call of `tool`: `{what, next, retryable}`, plus the service's own message
    under `detail` when it has no code in it (an invalid input names the field to fix). None when the failure is
    already plain words ("The team has no file named …"), which the model reads as it is. `change` says the tool is
    not known to be a read: a call of it that got no answer is one to check, never to send again. `app` is the tool's
    app in the tool list, for an error that names none."""
    words = words_of(output, change=change)
    if words is None:
        return None
    err = _error(output)
    app = app_name(tool, _object(err.get("details")) or {}, app)
    out: Json = {
        "what": words.what.format(app=app),
        "next": words.next.format(app=app),
        "retryable": words.retryable,
    }
    message = err.get("message") if err else (output if isinstance(output, str) else None)
    if isinstance(message, str) and (said := plain(message)):
        out["detail"] = said
    return out


# Not frozen: tests replace the port's execute on the instance, as they do on the gateway executor it wraps.
@dataclass
class WordedTools:
    """The kernel's tool port with every failed call put into words for the model; `inner` runs the call."""

    inner: ToolExecutor

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        return self.told(tool, await self.inner.execute(tool, arguments, key=key, approval_token=approval_token))

    def told(self, tool: str, outcome: ToolOutcome) -> ToolOutcome:
        """`outcome` with what the model reads for it, and whether the same lookup may be sent again in this reply."""
        if outcome.ok or outcome.needs_review is not None or outcome.for_model is not None:
            return outcome
        # What the tool is comes from the port that ran it, with no further call: the gateway's executor says, and a
        # tool it does not know counts as a change. A port with no gateway behind it keeps each code's own words.
        kept = getattr(self.inner, "kept", None)
        op = kept(tool) if kept is not None else None
        change = kept is not None and (op is None or op.access != "read")
        words = words_of(outcome.output, change=change)
        if words is None:
            # Plain words already. A code kept beside them is for the record only.
            stored = _object(outcome.output) or {}
            return replace(outcome, for_model={"error": stored["error"]}) if "code" in stored else outcome
        said = worded(tool, outcome.output, change=change, app=op.module_name if op is not None else None)
        may_pass = words.may_pass and not change and not refused(_error(outcome.output))
        return replace(outcome, for_model=said, may_pass=may_pass)


class ReplyTools(WordedTools):
    """The tool port of an agent's reply: a call tools-service does not answer is a failed outcome, so the reply goes
    on, and it is not sent again from here, since a change may have been made. The record names the app from the list
    last read and nothing of the error, which can hold an address."""

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        try:
            outcome = await self.inner.execute(tool, arguments, key=key, approval_token=approval_token)
        except ServiceUnreachable:
            kept = getattr(self.inner, "kept", None)
            op = kept(tool) if kept is not None else None
            error: Json = {"code": UNANSWERED, "status": 503}
            if op is not None:
                error["details"] = {"app": op.module_name}
            outcome = ToolOutcome(False, {"error": error})
        return self.told(tool, outcome)
