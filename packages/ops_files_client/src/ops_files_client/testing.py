"""files-service's public file routes as services call them through FilesClient (kb-service, documents-service),
faked with httpx MockTransport so a service's tests never boot another service's app. The fake keeps what the real
service promises: a route answers 403 `scope_required` to a token without the `files:<action>` it needs
(`ROUTE_SCOPES`), a file belongs to the team its token names, the same bytes in one team are stored once, and bytes
are readable only once scanned clean (423 before)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NamedTuple, cast

import httpx

from ops_files_client import FilesClient
from ops_identity import ServiceClient, dev_service_signer


class RouteScope(NamedTuple):
    method: str
    # `{name}` stands for one path segment.
    path: str
    action: str


# The `files:<action>` each route the fake answers needs, as files-service's `service_scope(...)` and the scan hook give
# it. `handle` decides from this table, and files-service's tests/test_fake_scopes_match.py sends every row to the real
# app, so a row cannot drift from the service.
ROUTE_SCOPES: tuple[RouteScope, ...] = (
    RouteScope("POST", "/v1/files", "create"),
    RouteScope("POST", "/v1/files/scan-results", "decide"),
    RouteScope("POST", "/v1/files/{file}/references", "edit"),
    RouteScope("DELETE", "/v1/files/{file}/references/{type}/{ref}", "edit"),
    RouteScope("GET", "/v1/files", "view"),
    RouteScope("GET", "/v1/files/limits", "view"),
    RouteScope("GET", "/v1/files/{file}", "view"),
    RouteScope("GET", "/v1/files/{file}/content", "view"),
)


def _needed(request: httpx.Request) -> str | None:
    """The action the route needs, or None for a route the fake does not answer."""
    for route in ROUTE_SCOPES:
        if route.method == request.method and re.fullmatch(re.sub(r"\{\w+\}", "[^/]+", route.path), request.url.path):
            return route.action
    return None


def _claims(request: httpx.Request) -> dict[str, Any]:
    token = request.headers.get("Authorization", "").removeprefix("Bearer ")
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(
        status, json={"success": False, "error": {"code": code, "message": message, "status": status}}
    )


@dataclass
class FakeFilesService:
    files: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    blobs: dict[str, bytes] = field(default_factory=dict[str, bytes])
    # A file's references, (type, refId) pairs; attaching the same pair twice keeps one, as files-service does.
    references: dict[str, set[tuple[str, str]]] = field(default_factory=dict[str, set[tuple[str, str]]])
    # A status every call answers with, standing in for a files-service that refuses kb-service's token.
    refuse: int | None = None
    # Purposes a scanner clears the moment they are written; every other file waits for a scan result.
    clean_on_write: tuple[str, ...] = ()
    # What its upload limits say of scanning.
    scanning: bool = True

    def _info(self, f: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in f.items() if k != "tenant"}

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.refuse is not None:
            return _error(self.refuse, "unauthorized", "Sign in, or send a valid API key.")
        claims = _claims(request)
        tenant, team = claims.get("tenant_id"), claims.get("team_id")
        scopes = cast(list[str], claims.get("scopes") or [])
        path = request.url.path
        needed = _needed(request)
        if needed is not None and f"files:{needed}" not in scopes:
            return _error(403, "scope_required", f"This service token does not hold the files:{needed} scope.")
        if request.method == "POST" and path == "/v1/files":
            data = request.content
            digest = hashlib.sha256(data).hexdigest()
            same = next(
                (f for f in self.files.values() if (f["tenant"], f["team"], f["digest"]) == (tenant, team, digest)),
                None,
            )
            if same is not None:
                return httpx.Response(201, json={"data": {"file": self._info(same), "deduplicated": True}})
            fid = f"fil_{len(self.files) + 1:04d}"
            p = request.url.params
            self.files[fid] = {
                "id": fid, "tenant": tenant, "team": team, "name": p["name"], "mime": request.headers["Content-Type"],
                "size": len(data), "digest": digest, "purpose": p["purpose"], "uploadedBy": p["uploadedBy"],
                "scan": {"status": "clean" if p["purpose"] in self.clean_on_write else "pending"}, "referenceCount": 0,
                "sensitivity": p.get("sensitivity", "internal"), "uploadedAt": datetime.now(UTC).isoformat(),
            }  # fmt: skip
            self.blobs[fid] = data
            return httpx.Response(201, json={"data": {"file": self._info(self.files[fid]), "deduplicated": False}})
        if request.method == "POST" and path == "/v1/files/scan-results":
            body = json.loads(request.content)
            f = self.files.get(body["fileId"])
            if f is None or f["tenant"] != tenant:
                return _error(404, "not_found", "no such file")
            f["scan"] = {"status": body["status"], "engine": body.get("engine")}
            return httpx.Response(200, json={"data": self._info(f)})
        if request.method == "POST" and (m := re.fullmatch(r"/v1/files/([^/]+)/references", path)):
            f = self.files.get(m.group(1))
            if f is None or (f["tenant"], f["team"]) != (tenant, team):
                return _error(404, "not_found", "no such file in this team")
            if f["scan"]["status"] != "clean":
                return _error(409, "file_not_clean", f"the file is {f['scan']['status']}")
            body = json.loads(request.content)
            refs = self.references.setdefault(f["id"], set())
            refs.add((body["type"], body["refId"]))
            f["referenceCount"] = len(refs)
            return httpx.Response(200, json={"data": self._info(f)})
        if request.method == "DELETE" and (m := re.fullmatch(r"/v1/files/([^/]+)/references/([^/]+)/([^/]+)", path)):
            f = self.files.get(m.group(1))
            if f is None or (f["tenant"], f["team"]) != (tenant, team):
                return _error(404, "not_found", "no such file in this team")
            refs = self.references.setdefault(f["id"], set())
            refs.discard((m.group(2), m.group(3)))
            f["referenceCount"] = len(refs)
            return httpx.Response(200, json={"data": self._info(f)})
        if request.method == "GET" and path == "/v1/files":
            # The team's files whose name holds `search`, as files-service's list answers (the file lookup).
            asked = request.url.params.get("search", "").lower()
            rows = [
                self._info(f)
                for f in self.files.values()
                if (f["tenant"], f["team"]) == (tenant, team) and asked in str(f["name"]).lower()
            ]
            return httpx.Response(200, json={"data": {"data": rows, "pagination": {"total": len(rows)}}})
        if request.method == "GET" and path == "/v1/files/limits":
            return httpx.Response(200, json={"data": {"perPurpose": [], "scanning": self.scanning}})
        if m := re.fullmatch(r"/v1/files/([^/]+)(/content)?", path):
            f = self.files.get(m.group(1))
            if f is None or (f["tenant"], f["team"]) != (tenant, team):
                return _error(404, "not_found", "no such file in this team")
            if not m.group(2):
                # One file's detail names what uses it, as files-service's FileDetail does.
                used = sorted(self.references.get(f["id"], set()))
                refs = [{"type": t, "id": r, "name": r, "addedAt": "2026-01-01T00:00:00Z"} for t, r in used]
                return httpx.Response(200, json={"data": {**self._info(f), "references": refs}})
            if f["scan"]["status"] != "clean":
                return _error(423, "not_scanned", f"the file is {f['scan']['status']}")
            return httpx.Response(200, content=self.blobs[f["id"]])
        return _error(404, "no_route", f"{request.method} {path} is not faked")

    def client(self, *, service: str = "kb", scopes: list[str] | None = None) -> FilesClient:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handle), base_url="http://files")
        granted = scopes if scopes is not None else ["files:view", "files:create", "files:edit"]
        return FilesClient(ServiceClient(http, dev_service_signer(), service, "files", granted))
