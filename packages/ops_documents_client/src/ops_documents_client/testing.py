"""documents-service's readings and extractions as services call them through DocumentsClient, faked with httpx
MockTransport so a service's tests never boot documents-service. It keeps what the real service promises: a route
answers 403 `scope_required` to a token without the `documents:<action>` it needs (`ROUTE_SCOPES`), one reading per
file and OCR choice, a file with no text read with its page listed as unread, a file read in the background
answering 202 and finishing after `polls` polls, and one extraction per Idempotency-Key (the key with another request
is 409)."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from typing import NamedTuple, TypedDict

import httpx

from ops_documents_client import DocumentsClient
from ops_identity import ServiceClient, dev_service_signer
from ops_service_kit.http import Json, JsonList, PageJSON


def _error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"success": False, "error": {"code": code, "message": message}})


class RouteScope(NamedTuple):
    method: str
    # `{name}` stands for one path segment.
    path: str
    action: str


# The `documents:<action>` each route the fake answers needs, as documents-service's `service_scope(...)` gives it.
# `handle` decides from this table, and documents-service's tests/test_fake_scopes_match.py sends every row to the real
# app, so a row cannot drift from the service.
ROUTE_SCOPES: tuple[RouteScope, ...] = (
    RouteScope("GET", "/v1/document-types", "view"),
    RouteScope("POST", "/v1/documents/readings", "run"),
    RouteScope("GET", "/v1/documents/readings/{file}", "view"),
    RouteScope("POST", "/v1/documents/extractions", "run"),
    RouteScope("POST", "/v1/documents/extractions/{extraction}/corrections", "edit"),
    RouteScope("GET", "/v1/documents/extractions/{extraction}", "view"),
    RouteScope("POST", "/v1/documents/splits", "run"),
    RouteScope("GET", "/v1/documents/splits/{split}", "view"),
)


def _needed(request: httpx.Request) -> str | None:
    """The action the route needs, or None for a route the fake does not answer."""
    for route in ROUTE_SCOPES:
        if route.method == request.method and re.fullmatch(re.sub(r"\{\w+\}", "[^/]+", route.path), request.url.path):
            return route.action
    return None


def _scopes(request: httpx.Request) -> list[str]:
    """The scopes the request's service token claims."""
    body = request.headers.get("Authorization", "").removeprefix("Bearer ").split(".")[1]
    return list(json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))).get("scopes") or [])


class FakeType(TypedDict):
    """A document type as the list answers it."""

    id: str
    name: str
    description: str | None
    latestVersion: int


class FakeTypesPage(TypedDict):
    data: list[FakeType]
    pagination: PageJSON
    facets: dict[str, dict[str, int]]


class HeldExtraction(TypedDict):
    """An extraction asked for under one Idempotency-Key: the request it was asked with and the polls it has left."""

    request: Json
    id: str
    polls: int


class HeldSplit(TypedDict):
    """The one split of a file: asking again answers it. `polls` are the reads it has left before it finishes."""

    id: str
    fileId: str
    polls: int


@dataclass
class FakeDocumentsService:
    # Each file's pages of text, by file id; a file missing here has no text, even by OCR.
    pages: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    # Polls a reading or an extraction takes before it finishes, standing in for a file read in the background.
    polls: int = 0
    # A refusal every call answers with, standing in for a file documents-service cannot read.
    refuse: tuple[int, str, str] | None = None
    keys: dict[str, HeldExtraction] = field(default_factory=dict[str, HeldExtraction])
    # Readings made, by (file id, OCR mode); a second ask for the same pair reads nothing.
    readings: dict[tuple[str, str], int] = field(default_factory=dict[tuple[str, str], int])
    reads: int = 0
    # The team's document types, answered a page of `type_page_size` at a time as the real list is.
    types: list[FakeType] = field(default_factory=list[FakeType])
    type_page_size: int = 20
    # The documents a file splits into, by file id: each as documents-service lists a split's document.
    segments: dict[str, list[Json]] = field(default_factory=dict[str, list[Json]])
    # Splits made, by file id: one per file, so a second ask answers the first.
    splits: dict[str, HeldSplit] = field(default_factory=dict[str, HeldSplit])
    # Typed values saved on a read, by extraction id: each call's body as documents-service receives it.
    corrections: dict[str, list[Json]] = field(default_factory=dict[str, list[Json]])
    _running: dict[str, HeldExtraction] = field(default_factory=dict[str, HeldExtraction])

    def _split(self, held: HeldSplit) -> Json:
        done = held["polls"] <= 0
        found: JsonList = [*self.segments.get(held["fileId"], [])] if done else []
        return {
            "id": held["id"],
            "fileId": held["fileId"],
            "status": "done" if done else "running",
            "segments": found,
            "error": None,
        }

    def _reading(self, file_id: str, ocr: str) -> Json:
        texts = self.pages.get(file_id)
        pages: JsonList
        if not texts:
            pages = [{"number": 1, "source": "none", "text": "", "unreadReason": "no text found, even by OCR"}]
        else:
            pages = [{"number": n, "source": "text", "text": t} for n, t in enumerate(texts, 1)]
        return {
            "fileId": file_id,
            "digest": f"dig_{file_id}",
            "status": "done",
            "readerVersion": "reading-1",
            "settings": {"ocr": ocr, "language": "eng"},
            "pagesTotal": len(pages),
            "pagesDone": len(pages),
            "pages": pages,
        }

    def _pending(self, file_id: str, ocr: str) -> Json:
        return {**self._reading(file_id, ocr), "status": "reading", "pagesDone": 0, "pages": None}

    def _answer(self, extraction_id: str, file_id: str) -> Json:
        texts = self.pages.get(file_id)
        if not texts:
            return {"id": extraction_id, "status": "unreadable", "outcome": "unreadable", "fileId": file_id}
        return {"id": extraction_id, "status": "done", "outcome": "ok", "fileId": file_id}

    def _types_page(self, page: int) -> FakeTypesPage:
        size, total = self.type_page_size, len(self.types)
        pages = max(1, -(-total // size))
        window = PageJSON(
            page=page, pageSize=size, total=total, totalPages=pages, hasNext=page < pages, hasPrev=page > 1
        )
        return FakeTypesPage(data=self.types[(page - 1) * size : page * size], pagination=window, facets={})

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.refuse is not None:
            return _error(*self.refuse)
        needed = _needed(request)
        if needed is not None and f"documents:{needed}" not in _scopes(request):
            return _error(403, "scope_required", f"This service token does not hold the documents:{needed} scope.")
        path = request.url.path
        if request.method == "GET" and path == "/v1/document-types":
            return httpx.Response(200, json={"data": self._types_page(int(request.url.params.get("page", "1")))})
        if request.method == "POST" and path == "/v1/documents/readings":
            body = json.loads(request.content)
            asked = (str(body["fileId"]), str(body.get("ocr") or "auto"))
            left = self.readings.setdefault(asked, self.polls)
            if left:
                return httpx.Response(202, json={"data": self._pending(*asked)})
            return httpx.Response(200, json={"data": self._reading(*asked)})
        if request.method == "GET" and path.startswith("/v1/documents/readings/"):
            asked = (path.rsplit("/", 1)[-1], request.url.params.get("ocr", "auto"))
            if asked not in self.readings:
                return httpx.Response(200, json={"data": {**self._pending(*asked), "status": "none"}})
            self.readings[asked] = max(0, self.readings[asked] - 1)
            if self.readings[asked]:
                return httpx.Response(200, json={"data": self._pending(*asked)})
            return httpx.Response(200, json={"data": self._reading(*asked)})
        if request.method == "POST" and path == "/v1/documents/extractions":
            body = json.loads(request.content)
            key = request.headers["Idempotency-Key"]
            if key in self.keys and self.keys[key]["request"] != body:
                return _error(409, "idempotency_conflict", "the key was used for another request")
            if key not in self.keys:
                self.reads += 1
                self.keys[key] = {"request": body, "id": f"ext_{self.reads}", "polls": self.polls}
            held = self.keys[key]
            if held["polls"]:
                self._running[held["id"]] = held
                return httpx.Response(202, json={"data": {"id": held["id"], "status": "running"}})
            return httpx.Response(200, json={"data": self._answer(held["id"], body["fileId"])})
        if request.method == "POST" and path.startswith("/v1/documents/extractions/") and path.endswith("/corrections"):
            extraction_id = path.split("/")[-2]
            self.corrections.setdefault(extraction_id, []).append(json.loads(request.content))
            return httpx.Response(200, json={"data": {"id": extraction_id, "status": "done"}})
        if request.method == "GET" and path.startswith("/v1/documents/extractions/"):
            held = self._running.get(path.rsplit("/", 1)[-1])
            if held is None:
                return _error(404, "not_found", "no such extraction")
            held["polls"] -= 1
            if held["polls"] > 0:
                return httpx.Response(200, json={"data": {"id": held["id"], "status": "running"}})
            return httpx.Response(200, json={"data": self._answer(held["id"], str(held["request"]["fileId"]))})
        if request.method == "POST" and path == "/v1/documents/splits":
            file_id = str(json.loads(request.content)["fileId"])
            held = self.splits.setdefault(
                file_id, {"id": f"spl_{len(self.splits) + 1}", "fileId": file_id, "polls": self.polls}
            )
            return httpx.Response(202, json={"data": self._split(held)})
        if request.method == "GET" and path.startswith("/v1/documents/splits/"):
            found = [h for h in self.splits.values() if h["id"] == path.rsplit("/", 1)[-1]]
            if not found:
                return _error(404, "not_found", "no such split")
            found[0]["polls"] -= 1
            return httpx.Response(200, json={"data": self._split(found[0])})
        return _error(404, "no_route", f"{request.method} {path} is not faked")

    def client(self, *, service: str = "agents", scopes: list[str] | None = None) -> DocumentsClient:
        """A client claiming `scopes`: `documents:view` and `documents:run` unless given, as
        `DocumentsClient.from_settings` does. A service's test passes the scopes that service claims."""
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handle), base_url="http://documents")
        granted = scopes if scopes is not None else ["documents:view", "documents:run"]
        return DocumentsClient(ServiceClient(http, dev_service_signer(), service, "documents", granted))
