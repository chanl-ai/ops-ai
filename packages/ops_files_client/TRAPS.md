# Known traps: packages/ops_files_client

- A route added to the fake => add its row to `ROUTE_SCOPES` with the action files-service's `service_scope(...)` gives it, or the fake answers it to any token; `services/files-service/tests/test_fake_scopes_match.py` sends every row to the real app
- A caller's test passes with `client()` but the service is refused in a deployment => build the client with the `scopes=[...]` list the service's `FilesClient.from_settings` claims, so the test holds the same token
