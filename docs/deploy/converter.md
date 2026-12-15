# The converter worker

Status: current. Proven locally; not yet run on a client's servers. Optional: without it Word files and decks show
text only.

The converter draws a `.docx` or `.pptx` file as a PDF so documents-service can show it as pages. It is a small
separate container (the `converter` target of `deploy/fly/Dockerfile`, code in `deploy/images/converter`) that runs
LibreOffice, which is licensed MPL-2.0. It accepts only those
two file types.

## What it does

| Request | Answer |
|---|---|
| `GET /health` | `200 {"status":"ok"}` |
| `POST /convert?name=<file name>`, the raw bytes as the body | `200 application/pdf` |
| A name that does not end in `.docx` or `.pptx` | `415` |
| A body over 50 MB | `413` |
| One conversion running and `OPS_CONVERTER_MAX_WAITING` requests already waiting | `503` with `Retry-After: 30`, answered before the body is read |
| Bytes that are not a zip file, or a file LibreOffice cannot open | `422` |
| A conversion over 90 seconds | `504`; LibreOffice and every process it started are killed |
| A drawing over 200 MB | `422` |

One conversion runs at a time; up to `OPS_CONVERTER_MAX_WAITING` more requests (default 2) wait for it, and the next is
turned away with `503`. The start-up line says the value in force. Each conversion gets a fresh temporary folder and its
own LibreOffice profile. Decks are exported with their hidden slides, so slide N of a deck is page N of the PDF.

### Busy worker, as documents-service sees it

A `503` is asked again after the number of whole seconds in `Retry-After` (at most 30; 2 seconds per try when the
header is missing or not a whole number), up to 3 tries in all. The worker names 30 seconds, so a reading waits two
times 30 seconds, about a minute from the first ask to the last, before it fails with code `converter_busy`, with no
drawing and no pages; the next ask for the file reads it again. The wait is the reading's job queued again, due after
those seconds: no reading slot or lease is held while it waits, any server may take it up, and a restart does not lose
it. A minute does not cover a conversion that runs to its
90-second limit, so a worker kept busy by slow files can still end a reading as busy. A timeout, an unreachable worker
and the other answers above keep today's behaviour: the file is read as text only.

## What it can reach

The container needs no network: documents-service sends it the bytes and takes the PDF back. It holds no settings,
keys or database login. documents-service waits for files-service to scan each drawing clean before it shows it.

| Limit | Compose | Kubernetes | Dev (`make converter-up`) |
|---|---|---|---|
| Network in | `documents` only, on the internal `converter` network; no published port | NetworkPolicy `converter-isolated`: ingress from `documents` pods on 8770 only | `127.0.0.1:8780+offset`, through a relay container |
| Network out | None: the network is `internal: true` | None: the policy's egress list is empty, DNS included | None: the converter's network is `--internal`; only the relay, which runs no LibreOffice, is also on the host's |
| Filesystem | Read-only root; tmpfs `/tmp` 512 MB and `/home/ops` 256 MB | Read-only root; emptyDir `/tmp` and `/home/ops`, 512 MB each | Read-only root; tmpfs as Compose |
| User | uid 10001, every capability dropped, no new privileges | uid 10001, RuntimeDefault seccomp, every capability dropped, no service account token | As Compose |
| Memory and processes | 1 GB, 256 processes | 1 Gi | 1 GB, 256 processes |
| Time and size | 50 MB in, 200 MB out, 90 s per file (`OPS_CONVERTER_TIMEOUT_S`) | Same | Same |
| Waiting | 1 converting and 2 waiting (`OPS_CONVERTER_MAX_WAITING`), the rest `503` | Same | Same |

NetworkPolicy holds only where the cluster's network plugin enforces it. Kubernetes has no per-pod process limit; the
node's `podPidsLimit` applies.

## On the one staging machine

Staging runs the converter as one more process of its single Fly machine (`[process.converter]` in
`deploy/fly/processes.toml`, started before documents-service), on `127.0.0.1:8780`, because the code runner holds 8770
there. It is not isolated: none of the limits in the table above apply to it.

| Limit | Compose and Kubernetes | Staging |
|---|---|---|
| Network | None in or out beyond documents-service | The machine's own: loopback shared with every service, and outbound access |
| Environment | No settings, keys or database login | The machine's environment minus the names `withhold` lists in `processes.toml`; the other secrets and settings reach it |
| Filesystem | Read-only root, `/tmp` of 512 MB | The machine's root, including the `/data` volume |
| User | uid 10001, every capability dropped | The user every other process runs as: the `runtime` image sets none, so root |
| Memory and processes | 1 GB, 256 processes | None of its own: LibreOffice shares the machine's 4 GB with every service |

A file that breaks LibreOffice on staging can reach what the machine holds. Compose and Kubernetes installs run the
isolated container above, never this process.

## Memory and the waiting limit

Every request that gets past the door holds its whole upload in memory, up to 50 MB, until its conversion ends. The
waiting limit is what bounds that, so it and the memory limit are set together:

| Waiting limit | Requests holding an upload | Uploads held at most |
|---|---|---|
| 0 | 1 | 50 MB |
| 2 (default) | 3 | 150 MB |
| 5 | 6 | 300 MB |

With no limit, 20 waiting uploads of 50 MB add up to 1 GB, the whole container, and the container is killed with every
conversion in flight. The rest of the 1 GB is LibreOffice, the conversion's files in `/tmp` (a tmpfs counts against the container's
memory) and the PDF read back, up to 200 MB. Raising the waiting limit by one adds up to 50 MB, so raise the memory
limit with it. The shipped Compose file and Kubernetes manifest pass the worker no settings; to change
`OPS_CONVERTER_MAX_WAITING` (or `OPS_CONVERTER_TIMEOUT_S`), add it to the container's environment.

## Turn it on in Compose

The service is in the `converter` profile, so an install that does not turn it on needs no extra image.

1. Build or load the `converter` image (`docker compose -f app.yaml -f build.yaml --profile converter build converter`
   from a checkout).
2. Set `OPS_DOCUMENTS_CONVERTER_URL=http://converter:8770` in the env file. Empty means off. One conversion may take `OPS_DOCUMENTS_CONVERTER__TIMEOUT_S` (default 120 seconds, above the worker's own 90). A file whose drawing failed is drawn again on an ask once its last try is `OPS_DOCUMENTS_CONVERTER__REDRAW_AFTER_S` old (default 86400, a day), at most `OPS_DOCUMENTS_CONVERTER__REDRAW_TRIES` times (default 3); a file the worker refuses (413, 415, 422) is not sent again.
3. Start with `--profile converter`.

## Turn it on in the dev stack

```
make converter-up              # builds the image once, runs ops-converter-<offset> behind a relay on 127.0.0.1:8780+offset
make up CONVERTER=1            # documents-service gets OPS_DOCUMENTS_CONVERTER_URL
make converter-down
```

The host port is 8780 plus `OPS_PORT_OFFSET` (8770 belongs to the code runner). A documents-service that is already
running keeps its old settings until `make restart CONVERTER=1`. The default stays off.

## Kubernetes and the release package

The base (`deploy/k8s/base/converter`) runs it and points documents at `http://converter:8770`, so every cluster draws
Word files and decks. The release package builds and loads the `converter` image with the other services.
