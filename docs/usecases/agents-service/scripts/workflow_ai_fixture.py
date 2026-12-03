"""The workflows and sample data behind uc-988 and uc-989, kept out of the readable steps. The shapes match the
workflow files on docs/usecases/workflows/sort-a-support-email-and-draft-the-reply.md and
read-an-invoice-file-into-fields.md."""

from __future__ import annotations

from typing import Any


def _end(node: str, outcome: str, **more: Any) -> dict[str, Any]:
    return {"id": node, "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": outcome, **more}}


def _wire(a: str, port: str, b: str) -> dict[str, Any]:
    return {"from": {"node": a, "port": port}, "to": {"node": b, "port": "in"}}


def sort_and_draft(workflow_id: str) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "id": workflow_id,
        "name": "Sort a support email and draft the reply",
        "nodes": [
            {
                "id": "start",
                "type": "ops.trigger.request",
                "typeVersion": 1,
                "parameters": {"inputSchema": {"type": "object", "required": ["subject", "body"]}},
            },
            {
                "id": "sort",
                "type": "ops.ai.classify",
                "typeVersion": 1,
                "parameters": {
                    "text": "$.input.body",
                    "categories": [
                        {"name": "billing", "description": "Charges, refunds, invoices and payment problems"},
                        {"name": "technical", "description": "Errors, sign-in trouble and features that do not work"},
                    ],
                },
            },
            {
                "id": "draft",
                "type": "ops.ai.draft",
                "typeVersion": 1,
                "parameters": {
                    "text": "$.input.body",
                    "instructions": "Write a short, polite reply that names the invoice number and says a refund is being checked.",
                },
            },
            _end("drafted", "drafted"),
            _end("other", "not_billing"),
            _end("failed", "failed", result="failed"),
        ],
        "connections": [
            _wire("start", "payload", "sort"),
            _wire("sort", "billing", "draft"),
            _wire("sort", "technical", "other"),
            _wire("sort", "otherwise", "other"),
            _wire("sort", "error", "failed"),
            _wire("draft", "ok", "drafted"),
            _wire("draft", "error", "failed"),
        ],
    }


BILLING_EMAIL = {
    "subject": "Charged twice for order 5521",
    "body": "Hello, invoice INV-5521 was charged to my card twice this week. Please refund the second charge. Thanks, Ada",
}

INVOICE = (
    b"INVOICE INV-2291\nSupplier: Northwind Paper Co.\nIssued: 2026-11-28\n"
    b"Total due: 1,284.50 CAD\nDue date: 2026-12-28\n"
)


def read_invoice(workflow_id: str) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "id": workflow_id,
        "name": "Read a supplier invoice",
        "nodes": [
            {
                "id": "start",
                "type": "ops.trigger.request",
                "typeVersion": 1,
                "parameters": {
                    "inputSchema": {
                        "type": "object",
                        "required": ["fileId"],
                        "properties": {"fileId": {"type": "string", "format": "file"}},
                    }
                },
            },
            {
                "id": "read",
                "type": "ops.ai.extract",
                "typeVersion": 1,
                "parameters": {
                    "file": "$.input.fileId",
                    "fields": [
                        {"key": "invoice_number", "type": "text"},
                        {"key": "supplier", "type": "text"},
                        {"key": "total", "type": "money"},
                        {"key": "due_date", "type": "date"},
                    ],
                },
            },
            _end("read_ok", "read"),
            _end("check", "needs_check"),
            _end("failed", "failed", result="failed"),
        ],
        "connections": [
            _wire("start", "payload", "read"),
            _wire("read", "ok", "read_ok"),
            _wire("read", "review", "check"),
            _wire("read", "unreadable", "failed"),
            _wire("read", "error", "failed"),
        ],
    }
