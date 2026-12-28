# Known traps: packages/ops_documents_client

- A route added to the fake => add its row to `ROUTE_SCOPES` with the action documents-service's `service_scope(...)` gives it, or the fake answers it to any token; `services/documents-service/tests/test_fake_scopes_match.py` sends every row to the real app
- A caller's test passes with `client()` but the service is refused in a deployment => build the client with the `scopes=[...]` list the service's `DocumentsClient.from_settings` claims, so the test holds the same token
