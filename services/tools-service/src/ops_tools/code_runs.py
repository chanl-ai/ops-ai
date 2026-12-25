"""Code operations: a builder's Python function, run on runner-service, that reaches other systems only through
the tools it is bound to.

The gateway decides a call to a code operation like any other, then this executor sends the function, the call's input
and a call token to the runner. The token is this service's own (HMAC, purpose `code-run`) and names the caller, the
tools the function may call and the secrets it may hand them, so the runner holds no grant: each `ops.call` comes back
to `POST /v1/code-runs/calls`, where the token is checked and the call is decided again as the caller's own gateway
call, with its own call row.

A secret reaches a call only as a handle, `{"$secret": NAME}`, replaced here by its value when NAME is one the operation
binds, the call is a read over http, and the argument becomes a query value; the value never enters the sandbox, and it
is scrubbed from the answer the function receives."""

from __future__ import annotations

import ast
import json
from dataclasses import asdict
from typing import Any, TypedDict, cast

from ops_access import can, encode_grid
from ops_agent_kernel.ports import ToolOutcome
from ops_identity import ActingForPerson, Principal, ServiceCallError, ServiceClient, ServiceUnreachable
from ops_policy import HmacSigner, TokenError, mint, verify
from ops_service_kit.errors import Forbidden, ServiceUnavailable, Unauthorized, Unprocessable, ValidationFailed
from ops_service_kit.http import Json

from .executor import URL_VAR
from .knowledge_tools import KnowledgeGrant
from .registry import Resolved
from .secrets import SecretMissing, SecretResolver
from .store.modules import CodeLimits, Operation
from .tools import ToolCaller

PURPOSE = "code-run"
# How long past the function's own time limit its calls are still accepted.
TOKEN_GRACE_S = 30
SECRET = "$secret"


class KnowledgeClaim(TypedDict):
    """The caller's `KnowledgeGrant` as the token carries it."""

    bases: list[str]
    all_team: bool


class RunClaims(TypedDict):
    """What `CodeExecutor.token` signs into a run's call token. Reads keep their `.get` defaults and `[]` raises, as
    on the untyped dict."""

    purpose: str
    tenant_id: str
    team_id: str | None
    module_team_id: str | None
    sub: str
    kind: str
    operation: str
    access: str
    bindings: list[str]
    secrets: list[str]
    key: str
    environment: str | None
    acting_for: dict[str, str] | None
    knowledge: KnowledgeClaim | None
    # Whether whoever the run was started for may read knowledge files; None for a run with nobody behind it.
    reads_knowledge_files: bool | None


def _claimed(grant: KnowledgeGrant) -> KnowledgeClaim:
    return {"bases": list(grant.bases), "all_team": grant.all_team}


def _reads_knowledge_files(caller: ToolCaller) -> bool | None:
    reader = caller.reads_as()
    if reader is None:
        return None
    try:
        can(reader, "knowledge", "view", team=caller.team_id, what="knowledge")
    except Forbidden:
        return False
    return True


def failed(code: str, message: str, **more: Any) -> ToolOutcome:
    return ToolOutcome(False, {"error": {"code": code, "message": message}, **more})


def imported_modules(source: str) -> list[str]:
    """The top-level modules a function's source imports, in order of first use; a relative import names none."""
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        raise ValidationFailed(f"The function does not parse: {e.msg} on line {e.lineno}.") from e
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module.split(".")[0])
    return list(dict.fromkeys(names))


def code_signer(secrets_key: str) -> HmacSigner:
    return HmacSigner.derived(secrets_key, PURPOSE)


class CodeExecutor:
    """Runs a code operation on runner-service. Without a runner every code operation fails `runner_unavailable`."""

    def __init__(self, runner: ServiceClient | None, signer: HmacSigner) -> None:
        self.runner = runner
        self.signer = signer

    def token(
        self,
        op: Operation,
        code: Json,
        caller: ToolCaller,
        key: str,
        env: str | None,
        *,
        module_team: str | None,
    ) -> str:
        limits = cast(CodeLimits | dict[str, float], code.get("limits") or {})
        claims: RunClaims = {
            "purpose": PURPOSE,
            "tenant_id": caller.tenant_id,
            "team_id": caller.team_id,
            # Whose secrets a handle reads: the function module's team, as for a tool call, never the caller's.
            "module_team_id": module_team,
            "sub": caller.sub,
            "kind": caller.kind,
            "operation": op["name"],
            "access": op["access"],
            "bindings": list(cast(list[str], code.get("bindings") or [])),
            "secrets": list(cast(list[str], code.get("secrets") or [])),
            "key": key,
            "environment": env,
            # The person the run's caller acts for, so a call the function makes acts for them too.
            "acting_for": (
                {k: v for k, v in asdict(caller.acting_for).items() if k != "access"} if caller.acting_for else None
            ),
            # A function's own search reads no more than the call that started it.
            "knowledge": _claimed(caller.grant) if caller.grant is not None else None,
            "reads_knowledge_files": _reads_knowledge_files(caller),
        }
        return mint(claims, self.signer, ttl_s=int(float(limits.get("timeS", 10)) + TOKEN_GRACE_S))

    async def check_imports(self, source: str, *, tenant: str, team: str | None) -> None:
        """Refuse a function that imports a module the runner's Python cannot, naming it (422
        `import_not_available`). The runner owns its build, so it is asked each time; when it cannot answer, the save
        is refused (503) rather than kept unchecked."""
        wanted = imported_modules(source)
        if not wanted:
            return
        if self.runner is None:
            raise ServiceUnavailable(
                "This gateway has no code runner to check the function's imports.", code="runner_unavailable"
            )
        try:
            answer = cast(Json, await self.runner.get("/v1/imports", tenant=tenant, team=team))
        except (ServiceUnreachable, ServiceCallError) as e:
            raise ServiceUnavailable(
                "The code runner did not answer, so the function's imports cannot be checked. Try again.",
                code="runner_unavailable",
            ) from e
        known = set(cast(list[str], answer.get("modules") or []))
        if missing := [m for m in wanted if m not in known]:
            raise Unprocessable(
                f"The code runner cannot import {missing[0]}: a function may import the standard library only.",
                code="import_not_available",
                details={"module": missing[0]},
            )

    async def run(
        self,
        op: Operation,
        args: Json,
        *,
        key: str,
        caller: ToolCaller,
        environment: str | None,
        module_team: str | None,
    ) -> ToolOutcome:
        code = cast(Json | None, op.get("code"))
        if not code or not code.get("source"):
            return failed("code_missing", f"{op['name']} has no function to run.")
        if self.runner is None:
            return failed("runner_unavailable", "This gateway has no code runner.")
        body = {
            "source": code["source"],
            "entry": code.get("entry") or "main",
            "input": args,
            "limits": code.get("limits") or {},
            "callToken": self.token(op, code, caller, key, environment, module_team=module_team),
        }
        try:
            result = cast(
                Json,
                await self.runner.post(
                    "/v1/runs", json=body, tenant=caller.tenant_id, team=caller.team_id, timeout=_timeout(code)
                ),
            )
        except ServiceUnreachable:
            return failed("runner_unavailable", "The code runner did not answer.")
        except ServiceCallError as e:
            return failed("runner_error", e.message)
        run = {k: result.get(k) for k in ("log", "calls", "createMs", "executeMs", "trace")}
        if result.get("ok"):
            return ToolOutcome(True, result.get("output"), view={"run": run})
        error = cast(Json, result.get("error") or {})
        return failed(str(error.get("code") or "runner_error"), str(error.get("message") or ""), run=run)


def _timeout(code: Json) -> float:
    limits = cast(CodeLimits | dict[str, float], code.get("limits") or {})
    return float(limits.get("timeS", 10)) + 15.0


def run_claims(token: str | None, signer: HmacSigner) -> RunClaims:
    """The claims of a call token this service minted for a run still in time; refused otherwise."""
    if not token:
        raise Unauthorized("A code run's call needs its call token.", code="code_run_token")
    try:
        claims = verify(token, signer)
    except TokenError as e:
        raise Unauthorized("This code run's call token is not valid or has expired.", code="code_run_token") from e
    if claims.get("purpose") != PURPOSE:
        raise Unauthorized("This is not a code run's call token.", code="code_run_token")
    # Minted by `token` above and checked by its signature, so its keys are the ones RunClaims names.
    return cast(RunClaims, claims)


def run_acting_for(claims: RunClaims) -> ActingForPerson | None:
    """The person a code run's calls act for, from its signed call token; None when the run acted for nobody."""
    named = claims.get("acting_for")
    if not named:
        return None
    # Only who the person is: a run's calls never carry the person's roles, so a Workspace tool holds no cell there.
    return ActingForPerson(sub=named["sub"], email=named["email"], name=named["name"], team_id=named["team_id"])


def run_reader(claims: RunClaims) -> Principal | None:
    """Whose rights a code run's calls open knowledge files with: whoever the run was started for, holding that one
    right or none. None when nobody is behind the run, which reads as its team. A token that does not say is refused
    unless a service started the run for nobody."""
    may = claims.get("reads_knowledge_files")
    if may is None and claims.get("kind") == "service" and not claims.get("acting_for"):
        return None
    sub, team = str((claims.get("acting_for") or claims)["sub"]), str(claims.get("team_id") or "")
    return Principal(
        kind="person",
        sub=sub,
        email="",
        name=sub,
        tenant_id=str(claims["tenant_id"]),
        team_id=team,
        team_ids=[team],
        roles={},
        scopes=[],
        auth_method="session",
        access={team: ["code_run"]},
        grids={"code_run": encode_grid([("knowledge", "view", "all")] if may else [])},
    )


def run_grant(claims: RunClaims) -> KnowledgeGrant | None:
    """The knowledge bases a code run's calls may search, as the call that started it was given them."""
    given = claims.get("knowledge")
    if given is None:
        return None
    return KnowledgeGrant(tuple(given["bases"]), bool(given["all_team"]))


def run_caller(claims: RunClaims) -> Principal:
    """The caller the run acts for, as the gateway decides each of its calls."""
    team = claims.get("team_id")
    kind = str(claims.get("kind"))
    return Principal(
        kind=kind if kind in ("person", "api_key", "service") else "service",  # pyright: ignore[reportArgumentType]
        sub=str(claims["sub"]),
        email="",
        name=str(claims["sub"]),
        tenant_id=str(claims["tenant_id"]),
        team_id=team,
        team_ids=[team] if team else [],
        roles={},
        scopes=[],
        auth_method="service" if kind == "service" else "session",
    )


def handles_in(args: Json) -> dict[str, str]:
    """Each top-level argument passed as a secret handle, argument name to secret name. A handle nested deeper is not
    placed anywhere, so it is refused."""
    found: dict[str, str] = {}
    for name, value in args.items():
        item: Any = value
        if isinstance(item, dict) and SECRET in item:
            found[name] = str(cast(Json, item)[SECRET])
        elif SECRET in json.dumps(item):
            raise Unprocessable("A secret handle is passed only as a whole argument.", code="secret_placement")
    return found


async def resolve_handles(
    claims: RunClaims,
    resolved: Resolved | None,
    args: Json,
    secrets: SecretResolver | None,
) -> tuple[Json, list[str]]:
    """`args` with each handle replaced by its secret's value, and the values to scrub from the answer. A handle is
    refused unless the operation binds the secret, the tool is a read over http, and the argument becomes a query
    value (not in the path, with no body template). A read function may not call a write: the gateway decided its own
    call as a read, so a write it made would skip the write's approval; a function that writes is marked write."""
    if claims.get("access") == "read" and resolved is not None and resolved.access == "write":
        target = resolved.operation["name"] if resolved.operation else "a write"
        raise Unprocessable(f"{claims['operation']} is a read, so it may not call {target}.", code="write_from_read")
    handles = handles_in(args)
    if not handles:
        return args, []
    unbound = sorted(set(handles.values()) - set(claims.get("secrets") or []))
    if unbound:
        raise Unprocessable(f"This function may not use the secret {', '.join(unbound)}.", code="secret_not_bound")
    op = resolved.operation if resolved else None
    if op is None or resolved is None or resolved.executor != "http" or resolved.access != "read":
        raise Unprocessable("A secret is handed only to a read over http.", code="secret_placement")
    in_path = set(URL_VAR.findall(str(op.get("path") or "").partition("?")[0]))
    if op.get("body") or (op.get("method") or "GET") not in ("GET", "DELETE") or in_path & set(handles):
        raise Unprocessable("A secret is handed to a call only as a query value.", code="secret_placement")
    if secrets is None:
        raise Unprocessable("This gateway has no secrets store.", code="secret_unavailable")
    try:
        values = await secrets.lookup(
            str(claims["tenant_id"]),
            claims.get("module_team_id"),
            sorted(set(handles.values())),
            tool=str(claims["operation"]),
            actor=str(claims["sub"]),
        )
    except SecretMissing as e:
        raise Unprocessable(
            f"The secret {', '.join(e.names)} is not set for this function's team.", code="secret_missing"
        ) from e
    filled = {**args, **{arg: values[name] for arg, name in handles.items()}}
    return filled, list(values.values())
