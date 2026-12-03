# Install on Kubernetes

Status: current.

If your platform team runs its workloads on a Kubernetes cluster, an install built around one machine's Docker does not fit, because it would bypass your ingress, your Secrets and your pod policies. This page shows how to install Ops AI on the cluster instead.

The install uses plain Kustomize, so your team can read, patch and review every manifest before it is applied. A base holds one folder for each service, and you copy an overlay for each environment. The images are the ones Compose runs, and PostgreSQL stays outside the cluster. The install has been proven on a local kind cluster. It has not yet run on a managed cloud cluster.

## What you need before you start

| Item | What you need |
|---|---|
| A cluster | `kubectl` with Kustomize, a namespace you may create, and a network plugin that enforces NetworkPolicy (Calico, Cilium or similar) |
| The manifests | A clone at the release tag: `git clone --branch v1.2.0 https://github.com/chanl-ai/ops-ai.git` |
| PostgreSQL | 15 or newer with the `vector` extension, installed by your DBA with one login per service ([Database](database.md)) |
| A model endpoint | Any OpenAI-compatible endpoint and its key |
| Python with `uv` | On the machine you install from, to write the Secrets |

## Install on your cluster

<!-- site: steps -->
1. **Install the database** with your DBA ([Database](database.md)). Keep the passwords in a private file, one
   `name=password` line each: `ops_migrator=<password>`, `ops_platform_runtime=<password>`, and likewise for agents,
   tools, models, kb, files and documents, eight lines in all.
2. **Copy the example overlay** and set every `<...>` in it: the registry and the release tag, the address people open,
   and the database's address in `postgres-endpoint.yaml`. The registry images are tagged `1.2.0`, without the `v`.

   ```bash
   cp -r deploy/k8s/overlays/example deploy/k8s/overlays/prod
   ```

3. **Write the Secrets and apply.** The script writes the Secret files beside the overlay, and git ignores them. The
   admin file holds five lines: `OPS_BOOTSTRAP_TENANT_NAME`, `OPS_BOOTSTRAP_TEAM_NAME`, `OPS_BOOTSTRAP_ADMIN_EMAIL`,
   `OPS_BOOTSTRAP_ADMIN_NAME` and `OPS_BOOTSTRAP_ADMIN_PASSWORD`.

   ```bash
   uv run python deploy/k8s/write_secrets.py --overlay deploy/k8s/overlays/prod --db-host postgres:5432 --db-name ops \
     --logins <logins file> --admin <admin file>
   kubectl apply -k deploy/k8s/overlays/prod
   kubectl -n ops-ai wait --for=condition=complete job/migrate --timeout=300s
   ```

4. **Connect a model.** Run the connect step twice, once for each key id. Put the two printed keys in a private file as `OPS_MODELS_KEY_AGENTS=` and `OPS_MODELS_KEY_DOCUMENTS=` lines. Then write the Secrets again with `--models <file>` and apply again.

   ```bash
   # Signs in as the first admin. The password is asked for at the terminal and never goes on the command line.
   kubectl -n ops-ai exec -it deploy/agents -- python /app/deploy/fly/connect_model.py --models-url http://models:8730 \
     --admin-email <first admin email> --base-url <endpoint>/v1 --key-ref <name of the stored key> --alias default \
     --model <id> --input-price <n> --output-price <n> --budget <cap> --key-id purpose:agents --password-stdin
   # again with purpose:documents
   ```

   The command works even though the agents pod is not ready yet, because `kubectl exec` needs only a running pod. Then save the provider's key in the console, under Settings › Workspace › Models › Connections, with the name you gave `--key-ref`.

5. **Route traffic** from your ingress or load balancer, with TLS, to the Service `proxy` on port 8080. Sign in as the
   first admin. If the ingress's pod or node addresses are outside the base's `OPS_FORMS_TRUSTED_PROXIES`, set it in
   the overlay (see the table below), or every caller counts as the ingress at sign-in.

## What success looks like

`kubectl -n ops-ai get pods` lists every workload as ready and the `migrate` job as complete. The proxy answers at `/api/platform/v1/health`, and the first admin can sign in at your address. Until you finish step 4, the agents pod stays unready, because its health check fails until a model is connected.

## How it runs

- Every pod runs as a non-root user with every capability dropped, the runtime's default seccomp profile and a read-only
  root filesystem. The console is the one pod with a writable root, because it writes its build at start.
- Each service gets its own Secret, which holds its own database login and only the keys it uses. As a result, no pod can act as another service or read another service's tables.
- A service that starts before the schema job has finished restarts until it has, so the two cannot race.
- The files and knowledge services keep their bytes on a 1 GiB volume each, and run one replica.
- A NetworkPolicy lets only the services that need it reach the platform's private API-key port. If your network plugin does not enforce NetworkPolicy, that port is open to every pod in the cluster.

## Settings you will change

| Setting | Where | What it does |
|---|---|---|
| Images and tag | The overlay's `kustomization.yaml` | The registry and release to run |
| Origin | The overlay | The address people open |
| Database address | `postgres-endpoint.yaml` | A Kubernetes object that points the in-cluster name `postgres` at your database's IP address. For a host name instead, change the Service `postgres` to type `ExternalName` with that host name, and delete the file |
| Volume size | The overlay | Raise the files and knowledge volumes above 1 GiB for real use |
| `OPS_FORMS_TRUSTED_PROXIES` | The overlay | Which addresses may set the client address for sign-in limits and hosted forms. The base trusts `10.0.0.0/8`, `172.16.0.0/12` and loopback. A cluster whose ingress sits in another range (`192.168.0.0/16`, `100.64.0.0/10`) adds it; the address of that terminator or load balancer, as the services see it, must be in `OPS_FORMS_TRUSTED_PROXIES`. Sign-in counts wrong passwords per caller address and reads that address through the trusted proxies only; with the terminator missing from the list, every caller counts as the terminator, and 50 wrong passwords from anyone lock password sign-in for everyone for the lockout time. List only the terminator's own range: a caller inside a trusted range can name the address it is counted as. A terminator that forwards TCP without adding `X-Forwarded-For` cannot pass the address on; there, set `OPS_SIGNIN_ADDRESS_MAX_FAILURES=0` to count per email and per person only |
| Plugins | The overlay | Mount a volume holding the plugins folder at `/plugins` in the tools and knowledge pods. The base mounts none |
| Feature flags | `OPS_FLAGS` in the overlay | The features turned on ([Feature flags](install.md#turn-on-a-feature-flag)) |

## Limits

- Each service runs one replica. Autoscaling and disruption budgets are not set.
- By default, each pod requests 50m CPU and 256 MiB of memory. The agents, worker, documents and console pods request 512 MiB, the code-tools runner 1 GiB and the proxy 128 MiB. Memory limits equal the requests, and no CPU limit is set.
- A Helm chart is planned. The Kustomize overlays carry the same choices.
- The app that serves chat widgets on your other sites has no image yet.
- Search by meaning needs a third model key and an embedding alias ([Set the embedding model](install.md#set-the-embedding-model)).
  `write_secrets.py --models` accepts an `OPS_MODELS_KEY_KB` line for it.

## Next

<!-- site: cards -->
- **[Monitor](monitoring.md)**: Pod status, health and logs.
- **[Upgrade](upgrade.md)**: Database first, then the new tag.
- **[Back up and restore](backup-and-restore.md)**: The database and the two volumes.
