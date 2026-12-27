"""One error class per kind of refusal, each carrying the API's error code, message and request id, so a caller can
branch on the class and quote the request id to support."""

from __future__ import annotations

from typing import Any, Literal, cast

from ._generated.codes import CODES, STATUSES

# The one error model's kinds (the agents service's RunFailure): what failed, so a caller knows whose move it is.
Kind = Literal["input", "refused", "upstream", "timeout", "internal"]
# The CLI's exit status per kind; 1 stays "the command itself failed" (a bad flag, no key).
EXIT_CODES: dict[str, int] = {"input": 2, "refused": 3, "upstream": 4, "timeout": 5, "internal": 6}


class OpsError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        request_id: str | None = None,
        details: Any = None,
        *,
        kind: Kind | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(f"{status} {code}: {message}" + (f" (request {request_id})" if request_id else ""))
        self.status, self.code, self.message, self.request_id, self.details = status, code, message, request_id, details
        # An upload that fails after its ticket names the file it started, so the caller can delete or retry it.
        self.file_id: str | None = None
        # The code's row in the one error model's table wins; then what the body says; the status only when neither.
        row = CODES.get(code)
        said = status_row(status)
        self.kind: Kind = row["kind"] if row else kind or said["kind"]
        self.retryable: bool = (
            bool(row["retryable"]) if row else retryable if retryable is not None else said["retryable"]
        )


def status_row(status: int) -> dict[str, Any]:
    """The row the services give a refusal by its status alone (generated from `row_for_status`): read only when a
    refusal carries no code the table knows and its body names no kind."""
    return STATUSES.get(status) or STATUSES[400 if 400 <= status < 500 else 500]


def kind_of_status(status: int) -> Kind:
    return status_row(status)["kind"]


class MissingCredential(ValueError):
    """A client was made with no credential. Nothing is read from OPS_* variables or the saved login unless the caller
    asks: pass `api_key=` or `access_token=`, or build the client with `OpsAI.from_login()`."""


class AmbiguousName(ValueError):
    """More than one agent has the name, so none is picked. `matches` holds each one (its id and name); pass the id."""

    def __init__(self, name: str, matches: list[dict[str, Any]]) -> None:
        self.name = name
        self.matches = matches
        ids = ", ".join(str(m.get("id")) for m in matches)
        super().__init__(f'{len(matches)} agents are named "{name}": {ids}. Pass the id of the one you mean.')


class RunFailed(Exception):
    """A run that failed, raised by `runs.wait(check=True)`: the run's `failure` in the one error model. `message` is
    for the builder, `user_message` is safe to show an end user, `retryable` says whether trying again can help."""

    def __init__(self, run: dict[str, Any]) -> None:
        f: dict[str, Any] = run.get("failure") or {}
        self.run = run
        self.run_id = str(run.get("id") or "")
        self.kind: Kind = f.get("kind") or "internal"
        self.code = str(f.get("code") or "internal_error")
        self.message = str(f.get("message") or run.get("error") or "The run failed.")
        self.user_message = str(f.get("userMessage") or "")
        self.retryable = bool(f.get("retryable"))
        self.retry_after: float | None = f.get("retryAfterSeconds")
        self.trace_id: str | None = f.get("traceId")
        self.step: str | None = f.get("nodeName") or f.get("nodeId")
        self.attempt: int | None = f.get("attempt")
        self.of: int | None = f.get("of")
        # Plain values beside the code: which clock ran out, which End the run reached.
        self.details: dict[str, Any] = dict(f.get("details") or {})
        super().__init__(self.line())

    def line(self) -> str:
        """`failed · upstream/tool_failed at "Find customer" · attempt 3 of 3 · retryable · trace 4f2c…`"""
        parts = [f"failed · {self.kind}/{self.code}" + (f' at "{self.step}"' if self.step else "")]
        if self.attempt:
            parts.append(f"attempt {self.attempt} of {self.of}" if self.of else f"attempt {self.attempt}")
        parts.append("retryable" if self.retryable else "not retryable")
        if self.trace_id:
            parts.append(f"trace {self.trace_id}")
        return " · ".join(parts) + f": {self.message}"


class BadRequest(OpsError):
    """400 or 422: the input was refused, including `step_up_required` and `approval_token_required`."""


class Unauthorized(OpsError):
    """401: no key, or a key the platform does not know."""


class Forbidden(OpsError):
    """403: the key's person or team may not do this."""


class NotFound(OpsError):
    """404, which is also what a team that cannot see a record gets."""


class Conflict(OpsError):
    """409: the record's state does not allow it, such as a run already running or a task already decided."""


class StaleBase(Conflict):
    """409 `stale_base`: the copy a save was made on is no longer the newest. `version`, `saved_by` and `saved_at`
    name the newer copy, so a caller can read it and apply again."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        details: object = self.details
        held = cast(dict[str, Any], details) if isinstance(details, dict) else {}
        self.version: int | None = held.get("version")
        self.saved_by: str | None = held.get("savedBy")
        self.saved_at: str | None = held.get("savedAt")


class UseSpec(BadRequest):
    """422 `use_spec`: PATCH /v1/agents/{id} was sent a field of what the agent does. `fields` names each one; save
    them on the spec (`agents.update` and `opsai agents update` do)."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        details: object = self.details
        held = cast(dict[str, Any], details) if isinstance(details, dict) else {}
        fields: object = held.get("fields")
        self.fields: list[str] = [str(f) for f in cast(list[Any], fields)] if isinstance(fields, list) else []


class PublishBlocked(BadRequest):
    """422 `cannot_publish`: something stops the version from being published. `problems` lists each blocker with
    its `kind` (a reference the brief names that the agent does not hold, an unread setting)."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        details: object = self.details
        held = cast(dict[str, Any], details) if isinstance(details, dict) else {}
        problems: object = held.get("problems")
        self.problems: list[dict[str, Any]] = cast(list[dict[str, Any]], problems) if isinstance(problems, list) else []


class EvalGateFailed(PublishBlocked):
    """422 `cannot_publish` stopped by the eval gate: the version's cases have not run since it changed
    (`eval_not_run`), it has none and the team requires them (`eval_no_cases`), or its run is below the pass rate
    (`eval_failed`). Run `agents.eval` and publish again."""


# The publish blockers that come from the eval gate (agents-service api/eval_gate.py).
EVAL_GATE_KINDS = frozenset({"eval_not_run", "eval_no_cases", "eval_failed"})


class RateLimited(OpsError):
    """429: over a budget or rate limit."""


class ServerError(OpsError):
    """5xx."""


_BY_STATUS: dict[int, type[OpsError]] = {
    400: BadRequest, 401: Unauthorized, 403: Forbidden, 404: NotFound, 409: Conflict, 422: BadRequest, 429: RateLimited
}  # fmt: skip


def error_for(status: int, error: dict[str, Any], request_id: str | None, text: str) -> OpsError:
    cls = _BY_STATUS.get(status) or (ServerError if status >= 500 else OpsError)
    if status == 409 and error.get("code") == "stale_base":
        cls = StaleBase
    if status == 422 and error.get("code") == "use_spec":
        cls = UseSpec
    if status == 422 and error.get("code") == "cannot_publish":
        details = error.get("details")
        problems = cast(dict[str, Any], details).get("problems") if isinstance(details, dict) else None
        listed = (
            [cast(dict[str, Any], p) for p in cast(list[Any], problems) if isinstance(p, dict)]
            if isinstance(problems, list)
            else []
        )
        gated = any((p.get("kind") or p.get("code")) in EVAL_GATE_KINDS for p in listed)
        cls = EvalGateFailed if gated else PublishBlocked
    return cls(
        status,
        str(error.get("code") or "error"),
        str(error.get("message") or text or "request refused"),
        error.get("requestId") or request_id,
        error.get("details"),
        kind=error.get("kind"),
        retryable=error.get("retryable"),
    )
