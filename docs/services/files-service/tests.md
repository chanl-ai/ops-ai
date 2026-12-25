# files tests

Status: current.

One test per failure mode. The list comes first; each row names the test that guards it. Every test runs
once per storage backend through the `harness` fixture in `conftest.py`:

| Backend | When it runs | Limits |
|---|---|---|
| `local` | Always | none; the filesystem store enforces every rule |
| `s3-moto` | Always (moto server in-process) | Moto accepts any presigned signature, so U1 and U3 skip |
| `s3-localstack` | When LocalStack answers on `OPS_FILES_LOCALSTACK_URL` (default `http://127.0.0.1:4566`) | none found; it verifies SigV4 signatures, signed headers, `If-None-Match` and Object Lock |
| `azure-azurite` | When Azurite answers on `OPS_FILES_AZURITE_URL` (default `http://127.0.0.1:10000/devstoreaccount1`) | Azurite returns "not implemented" for immutability policies and legal holds, so L2, L4 and L5 skip. Uses an account-key SAS, because Azurite has no Entra ID to issue a user delegation key |

```bash
docker run -d --name ops-files-localstack -p 4566:4566 -e SERVICES=s3 -e S3_SKIP_SIGNATURE_VALIDATION=0 localstack/localstack:3.8
docker run -d --name ops-files-azurite -p 10000:10000 mcr.microsoft.com/azure-storage/azurite azurite-blob --blobHost 0.0.0.0 --skipApiVersionCheck --loose
uv run pytest -rs
```

Without the two containers the LocalStack and Azurite cases skip and say why.

## Written documents

| # | Failure mode | Test |
|---|---|---|
| W1-W9 | Read without `files.view`, another team, a stale overwrite, a disturbed neighbour, raw HTML, a stopped draft, a repeated write, two documents merged into one file, a version number per section | `test_written.py` |
| W10 | Two writers who read the same revision both commit | `test_written_guards.py::test_two_writers_of_one_revision_cannot_both_commit` |
| W11 | A service with nobody behind it writes a document | `test_written_guards.py::test_a_service_with_nobody_behind_it_writes_no_document` |
| W12 | A link that runs code is kept in the text | `test_written_guards.py::test_a_link_that_is_not_web_or_mail_is_refused` |
| W13 | A delete leaves section rows or stored text | `test_written_guards.py::test_deleting_a_document_leaves_no_section_row_and_no_stored_text` |

## Upload

| # | Failure mode | Test |
|---|---|---|
| U1 | A presigned upload URL works for a different key | `test_upload.py::test_upload_url_bound_to_its_key` |
| U2 | An upload larger than the declared size is accepted | `test_upload.py::test_upload_larger_than_declared_refused` |
| U3 | The upload URL is reused after completion and replaces content that was already hashed and scanned | `test_upload.py::test_upload_url_cannot_replace_completed_content` |
| U4 | Bytes stored with a content type other than the declared one are accepted | `test_upload.py::test_content_type_other_than_declared_refused` |
| U5 | The stored bytes differ from the digest the client declared and nobody notices | `test_upload.py::test_digest_mismatch_detected` |
| U6 | Dedupe across teams hands one team another team's object | `test_upload.py::test_dedupe_never_crosses_teams` |
| U7 | Identical content in one team is stored twice | `test_upload.py::test_dedupe_within_team_reuses_object` |
| U8 | A user-supplied file name reaches the storage key (path traversal) | `test_upload.py::test_user_filename_never_in_storage_key` |

## Download

| # | Failure mode | Test |
|---|---|---|
| D1 | A download link serves bytes other than those uploaded (presign, upload, complete and download unwired) | `test_download.py::test_download_serves_the_uploaded_bytes` |
| D2 | A quarantined file can be downloaded, at upload or after the scan hook flags it | `test_download.py::test_download_of_quarantined_file_refused` |
| D3 | A file that has not been scanned can be downloaded | `test_download.py::test_download_before_scan_refused` |
| D4 | A team downloads another team's file | `test_download.py::test_cross_team_download_refused` |
| D5 | A signed GET lives longer than the configured maximum (read from the URL, not the service) | `test_download.py::test_signed_get_lifetime_capped` |
| D6 | A chat user (no `files.view`, no `knowledge.view`) cannot download the attachment they sent, or reads a knowledge base's file by a cited id | `test_api.py::test_a_chat_user_downloads_their_attachment_but_reads_nothing_of_a_knowledge_file` |

## Lifecycle

| # | Failure mode | Test |
|---|---|---|
| L1 | A referenced file is deleted | `test_lifecycle.py::test_delete_while_referenced_refused` |
| L2 | A file under legal hold is deleted, through the service or directly in storage | `test_lifecycle.py::test_delete_while_held_refused` |
| L3 | A file is deleted inside a keep-until-end retention period | `test_lifecycle.py::test_delete_within_retention_refused` |
| L6 | A knowledge snapshot expires while its source still uses it, never starts counting once let go, is never purged, or is purged while in use again | `test_snapshot_retention.py::test_a_snapshot_counts_its_30_days_from_release_not_from_upload` |
| L4 | Retention on an immutable file is shortened or removed through the service | `test_lifecycle.py::test_retention_not_shortened_on_locked_file` |
| L5 | Storage accepts an earlier retention date or a weaker mode on a locked object | `test_lifecycle.py::test_storage_refuses_shorter_retention` |
| L6 | Delete leaves earlier versions in a versioned bucket, so the bytes survive | `test_lifecycle.py::test_delete_removes_every_version` |
| L7 | Copy overwrites an existing object | `test_lifecycle.py::test_copy_never_overwrites` |

## Results

`uv run pytest -rs` with both containers running: 87 passed, 5 skipped.

| Backend | Failure modes run | Skipped |
|---|---|---|
| `local` | 20 of 20 | none |
| `s3-moto` | 18 of 20 | U1, U3 |
| `s3-localstack` | 20 of 20 | none |
| `azure-azurite` | 17 of 20 | L2, L4, L5 |

## Seen failing

Each test below was run against a deliberately broken implementation, seen failing for the stated reason,
and the code restored.

| Test | Broken by | Failure seen |
|---|---|---|
| U3 | Dropping `IfNoneMatch` from the S3 presign, granting `write` with `create` on the Azure SAS, removing the local overwrite check | `assert 200 >= 400` on local and LocalStack, `assert 201 >= 400` on Azurite |
| U3 | (found by the test, not seeded) the first version sent the ticket's `If-None-Match` header on the reuse, so it passed with the S3 guard removed | the test now drops that header, as a reuser would |
| U2 | Removing both size checks in `complete_upload` | failed on moto and Azurite; local and LocalStack still refused at the edge |
| U5 | Skipping the declared-digest comparison | `DID NOT RAISE DigestMismatchError` on all four |
| U6 | Dropping the team filter from `find_available_by_digest` | `assert True is False` (`deduplicated`) on all four |
| U8 | Appending the display name to the key | `re.fullmatch(...)` returned `None` on `../../../etc/passwd`; `InvalidKeyError` on the others |
| D2 | Removing the quarantine and scan-status checks in `download_url` | `DID NOT RAISE QuarantinedError` on all four |
| L2 | Removing the legal-hold check in `delete` | failed on local, moto and LocalStack (storage raised `ObjectLockedError` instead) |
| L5 | Making `check_retention_change` return early | failed on local, moto and LocalStack |

## Hosted service

Run with `make -C services/files-service test` (PostgreSQL from `make db-up`). Each row was seen failing with its
check removed.

| # | Failure mode | Test |
|---|---|---|
| H1 | A streamed write replaces an object that was already hashed and scanned (local, S3 on moto, Azure on obstore's memory store) | `test_byte_path.py::test_a_streamed_write_never_replaces_an_object` |
| H2 | Two concurrent completions of the same bytes leave two files | `test_store.py::test_two_completions_of_the_same_bytes_leave_one_available_file` |
| H3 | A member reads, completes, downloads or deletes another team's file | `test_api.py::test_another_teams_file_is_missing_on_every_route`; uc-094 |
| H4 | A file not scanned clean is downloaded or attached | `test_api.py::test_a_file_is_unreadable_until_the_scan_hook_says_clean`; uc-093 |
| H5 | A member who is not a team admin places a legal hold, or a held file is deleted | `test_api.py::test_a_held_file_is_not_deleted_and_only_an_admin_holds`; uc-093 |
| H6 | A file is judged by its name or declared type, not its bytes | `test_sniffing.py`, `test_api.py::test_a_file_is_recorded_as_what_its_bytes_are_not_its_declared_type`, `test_storage_settings.py::test_a_purposes_allowed_types_are_checked_against_the_bytes` |
| H7 | A proxy body longer than its ticket is stored | `test_api.py::test_a_proxy_body_longer_than_its_ticket_is_refused` |
| H8 | A storage-level hold behind the service's checks answers 500 | `test_api.py::test_a_storage_level_hold_refuses_a_delete_the_service_let_through` |
| H9 | A service's client treats another team's file as a generic error, or reads a pending file | `test_client.py` |
| H10 | Two completes of one ticket, concurrent or retried, delete the file | `test_api.py::test_two_completes_of_one_ticket_keep_the_file` |
| H11 | A retried upload or server write with one Idempotency-Key makes two files, or the key is reused for another request | `test_api.py::test_a_retried_upload_with_one_idempotency_key_is_one_file` |
| H12 | A member who is not an admin of the file's team sees its storage key | `test_api.py::test_the_storage_location_is_shown_to_the_teams_admins_only` |
