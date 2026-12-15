#!/usr/bin/env bash
# Prints what ci.yml runs for the changes since <base sha>, as key=value lines; the suites come from verify-changed.sh's
# plan so CI and a local run pick the same ones. Keys: full, services, packages (JSON lists), console, docs, scripts, code, usecases, mssql,
# service_jobs (the service matrix: one job per service, or per test shard and its checks for the long suites), release,
# lint_imports (a pull request with a full plan that changes a file the import contracts read: the lint-imports job),
# gateway_route (the same for the files the model gateway's Caddy route test reads: the gateway-route job).
# A push to rc/* or hotfix/* (GITHUB_REF) is always a full plan with release=true: the impact plan once skipped
# jobs on such a push and let a failure reach develop untested. ci.yml then also runs `checks` and release-proof.
# A push to develop is always a full plan (release=false), whatever its paths and whether or not the merge queue's run
# tested the commit: the queue and a pull request plan by path, so a change that only another suite catches (a service
# change that breaks a script test) is first checked here, before staging deploys it. Only a pull request or queue group
# that changes nothing against its base (CI_TRIVIAL) plans nothing.
# heavy=false on a pull request (unless CI_FULL=true): the slow jobs (repo, store-mssql, release-proof) then wait for the merge queue and develop pushes, which run them before anything reaches develop.
# The repo job's checks part is `make checks`, so a full plan with heavy=false runs it as ci.yml's `checks` job instead: that job's `if` reads full and heavy, and exactly one of the two runs the list on any plan.
# repo_jobs is the repo job's matrix: one entry per suite of the full plan outside the services, plus the check list,
# the script tests and the SDK/changelog checks, so they run side by side.
# A full plan runs what `make verify` runs, spread over jobs: every service of its suite list (make/python.mk,
# VERIFY_POOL) in the service matrix, and the rest of python-verify, sdk-verify and changelog-verify in one job.
set -euo pipefail
base=${1:?usage: ci-plan.sh <base sha | file of changed paths>}
cd "$(git rev-parse --show-toplevel)"
# CI_TRIVIAL=true (ci.yml, from scripts/ci_trivial.py: the pull request changes no file against its base) plans nothing
# for a pull request or a queue group, so a pull request that changes nothing is green in about a minute.
trivial=false
case "${GITHUB_EVENT_NAME:-}" in pull_request | merge_group) [ "${CI_TRIVIAL:-}" = true ] && trivial=true ;; esac
if [ "$trivial" = true ] && [ "${CI_FULL:-}" != true ]; then
  for k in full heavy release console docs scripts code mssql store usecases lint_imports gateway_route; do echo "$k=false"; done
  for k in repo_jobs services packages service_jobs mssql_jobs; do echo "$k=[]"; done
  echo "repo_pool="
  exit 0
fi
# A pull request's checkout is GitHub's test merge of the head into the base tip, whose first parent is that tip. The
# event's base.sha lags develop, so a diff from it counts every file develop gained since (a Makefile change made an
# unrelated pull request run the full plan); diffing from the tip leaves only the pull request's own change.
if [ "${GITHUB_EVENT_NAME:-}" = pull_request ] && [ ! -f "$base" ] && git rev-parse -q --verify HEAD^2 >/dev/null; then
  base=$(git rev-parse HEAD^1)
fi
# --no-renames: a moved file counts its old path too. A file of changed paths instead of a sha, as verify-changed.sh takes, for scripts/tests/test_ci_plan.py.
if [ -f "$base" ]; then changed=$(cat "$base"); else changed=$(git diff --no-renames --name-only "$base" HEAD); fi
flag() { if grep -qE "$1" <<<"$changed"; then echo true; else echo false; fi; }
json() { if [ "$#" -eq 0 ]; then echo '[]'; else printf '"%s",' "$@" | sed 's/,$//; s/^/[/; s/$/]/'; fi; }

release=false
case "${GITHUB_REF:-}" in refs/heads/rc/* | refs/heads/hotfix/*) release=true ;; esac
# CI_FULL=true (ci.yml sets it for a pull request titled with [ci full] or labelled ci:full) runs every job.
# A pull request plans the services and packages whose own files changed; the merge queue's run plans their dependants too,
# since that is where the combination is gated. Release, hotfix, main pushes and ci:full are not pull requests.
if [ "${GITHUB_EVENT_NAME:-}" = pull_request ] && [ "${CI_FULL:-}" != true ]; then export VERIFY_CHANGED_DEPTH=self; fi
develop_push=false
if [ "${GITHUB_EVENT_NAME:-}" = push ] && [ "${GITHUB_REF:-}" = refs/heads/develop ]; then develop_push=true; fi
if [ "$release" = true ] || [ "$develop_push" = true ] || [ "${CI_FULL:-}" = true ]; then plan="plan: full"; else
  plan=$(VERIFY_CHANGED_PLAN=jobs scripts/verify-changed.sh "$base")
fi
if grep -qx 'plan: full' <<<"$plan"; then
  full=true; packages=(); rest=()
  read -r -a pool <<<"$(make -s -f make/python.mk -f /dev/stdin <<<'print-pool: ; @echo $(VERIFY_POOL)' print-pool 2>/dev/null)"
  services=(); rest=()
  for p in "${pool[@]}"; do
    if [ -d "services/${p#pool-}-service" ]; then services+=("${p#pool-}-service"); else rest+=("$p"); fi
  done
else
  full=false; rest=()
  read -r -a jobs <<<"$(sed -n 's/^jobs: //p' <<<"$plan")"
  services=(); packages=()
  for j in ${jobs[@]+"${jobs[@]}"}; do
    if [ -d "services/$j" ]; then
      # A planned service has no verify target.
      grep -q '^verify:' "services/$j/Makefile" && services+=("$j")
    elif [ -d "packages/$j/tests" ]; then
      packages+=("$j")
    fi
  done
fi
# The long suites run as test shards (scripts/test_shard.py) beside one job for their lint, types and gates. A shard
# stays under about 12 minutes of tests; fewer, longer shards pay the checkout, setup and database container once each
# (measured 2026-11: 45 to 60 seconds of every job against 300 for a shard's tests).
declare -A SHARDS=([agents-service]=4 [tools-service]=3)
# Services whose verify takes under 3 minutes share one job (one checkout, setup and database), run one after the other
# with a result line each; kb-service and platform-service take 7 to 11 minutes and keep their own.
SHORT=(documents-service files-service models-service runner-service)
jobs_json=(); short=()
for svc in ${services[@]+"${services[@]}"}; do
  n=${SHARDS[$svc]:-0}
  if [ "$n" -eq 0 ]; then
    if [[ " ${SHORT[*]} " == *" $svc "* ]]; then short+=("$svc"); else jobs_json+=("{\"service\":\"$svc\",\"part\":\"verify\"}"); fi
    continue
  fi
  jobs_json+=("{\"service\":\"$svc\",\"part\":\"checks\"}")
  for i in $(seq 1 "$n"); do jobs_json+=("{\"service\":\"$svc\",\"part\":\"test $i/$n\"}"); done
done
if [ "${#short[@]}" -gt 0 ]; then jobs_json+=("{\"service\":\"${short[*]}\",\"part\":\"verify\"}"); fi
echo "full=$full"
heavy=true
if [ "${GITHUB_EVENT_NAME:-}" = pull_request ] && [ "${CI_FULL:-}" != true ]; then heavy=false; fi
echo "heavy=$heavy"
repo_json=()
if [ "$full" = true ]; then
  for p in ${rest[@]+"${rest[@]}"} checks scripts sdk; do repo_json+=("{\"part\":\"$p\"}"); done
fi
if [ "${#repo_json[@]}" -eq 0 ]; then echo "repo_jobs=[]"; else echo "repo_jobs=[$(IFS=,; echo "${repo_json[*]}")]"; fi
echo "release=$release"
# The suites of make verify that are not a service's, which a full plan's repo job runs through python-verify.
echo "repo_pool=${rest[*]+${rest[*]}}"
echo "services=$(json ${services[@]+"${services[@]}"})"
echo "packages=$(json ${packages[@]+"${packages[@]}"})"
# make verify runs the console and docs gates whatever changed, so a full plan does too.
if [ "$full" = true ]; then echo "console=true"; echo "docs=true"; else
  # The console builds on the generated SDK, so an SDK change runs it too; the use-case runner is TypeScript every UI
  # use case imports, so the console job type-checks it.
  echo "console=$(flag '^(apps/|sdk/|packages/usecase-runner/)')"
  echo "docs=$(flag '(\.md$|^docs/)')"
fi
# The script tests read ci.yml (test_ci_plan.py), so a workflow change runs them too; they also hold the parity and
# guard tests of docs/usecases/lib (test_usecase_deployed_guard.py), and they copy files out of deploy/fly and
# deploy/images (test_stg_prototype.py takes staging/apps.py and the chain list), so a change there runs them too: one
# of deploy/fly/staging/apps.py alone merged with the script tests skipped and broke develop.
echo "scripts=$(flag '^(scripts/|\.github/workflows/|docs/usecases/lib/|deploy/(fly|images)/)')"
# code=false for a change of documents only (markdown or docs/): the checks job then has nothing to check, and the
# leak scan and docs job still run. A use-case script or the harness under docs/usecases is code: the checks job lints
# it and runs make checks' usecase-outputs rule, which the docs job does not.
if [ "$full" = true ] || grep -vqE '(\.md$|^docs/)' <<<"$changed" \
  || grep -qE '^docs/usecases/.*\.(py|mjs|js|ts|sh)$' <<<"$changed"; then echo "code=true"; else echo "code=false"; fi
# usecases=false for a merge queue group whose diff from develop (the merge-base ci.yml passes) holds only docs (markdown,
# docs/, use-case scripts included) or tests: each pull request's own run already ran the use cases its diff picks, so
# the queue skips the four browser runners. Any other file in the group runs them; ci-ok still gates the group. A tests
# folder counts outside apps/*/src only (the console has a page route named tests), and the use-case harness
# (docs/usecases/lib) is code the shards run.
tests_or_docs='(\.md$|^docs/|^(tests|apps/[^/]+/tests|(services|packages|sdk|scripts)/(.*/)?tests)/|(^|/)test_[^/]*\.py$|\.(test|spec)\.[cm]?[jt]sx?$)'
if [ "${GITHUB_EVENT_NAME:-}" = merge_group ] && [ "$full" != true ] && ! grep -vqE "$tests_or_docs" <<<"$changed" \
  && ! grep -qE '^docs/usecases/lib/' <<<"$changed"; then
  echo "usecases=false"
else
  echo "usecases=true"
fi
# The SQL Server job runs the store, kit and identity suites and, per service, route tests that reach the database too
# (platform-service's policies and reply pins among them), so any service, package or database script change runs it;
# documents, the console, the SDK and scripts alone do not.
if [ "$full" = true ]; then mssql=true; else mssql=$(flag '^(services/|packages/|deploy/database/)'); fi
echo "mssql=$mssql"
# Its matrix: one entry per unit of scripts/mssql-store-tests.json (the shared packages, each service), all of them
# whenever the job runs; they run side by side, each with its own SQL Server.
if [ "$mssql" = true ]; then echo "mssql_jobs=$(python3 scripts/mssql_store_tests.py units)"; else echo "mssql_jobs=[]"; fi
# store: what compiles into a golden SQL Server file under deploy/database/golden/mssql, which ci.yml's golden-ddl job
# checks. A service's store/ and migrations/, packages/ops_store and deploy/database, plus the chain list and the packages
# a chain hosts besides its own service (HOSTED in deploy/database/models.py: the engine's store tables and the
# checkpointer's tables, which agents-service's chain migrates). Add a path here when HOSTED gains a package.
echo "store=$(flag '^services/[^/]+/(.+/)?store/|(^|/)migrations/|^packages/ops_store/|^deploy/database/|^deploy/images/chains$|^packages/ops_engine/src/ops_engine/store/|^packages/ops_checkpointer/src/ops_checkpointer/tables\.py$')"
# lint_imports: the import contracts (.importlinter) read alone, as ci.yml's lint-imports job, on a pull request whose plan
# is full. They are the lint-imports entry of `make checks`, which the checks job runs for a narrow plan and the repo job
# for a heavy one; a pull request's full plan (a change of make/python.mk or uv.lock) had neither, so a new `import httpx`
# in a service first met http-clients-in-their-owners in the merge queue. The checks job now runs there too, so this key
# repeats the entry on such a pull request. A narrow plan is false here: its checks job already runs the entry. The paths
# are the entry's own (check-paths.lint-imports in make/checks.mk), read from there so the plan holds no second copy.
lint_paths=$(make -s --no-print-directory -f make/checks.mk -f /dev/stdin print-paths <<<'print-paths: ; @:
$(info $(check-paths.lint-imports))')
: "${lint_paths:?make/checks.mk has no check-paths.lint-imports}"
if [ "$full" = true ] && [ "$heavy" = false ]; then echo "lint_imports=$(flag "$lint_paths")"; else echo "lint_imports=false"; fi
# gateway_route: the model gateway's route test (deploy/fly/tests/test_model_gateway_route.py), the gateway-route entry of
# `make checks`, which needs the image's Caddy and which only the checks job and the repo job's checks part install. The
# same gap as lint_imports: a pull request that also edits a make file plans the full suite without heavy, so neither job
# runs and the route first met a real Caddy in the merge queue. True on the same plans (full, not heavy), for the paths
# the entry names (check-paths.gateway-route), read from make/checks.mk so the plan holds no second copy.
gateway_paths=$(make -s --no-print-directory -f make/checks.mk -f /dev/stdin print-paths <<<'print-paths: ; @:
$(info $(check-paths.gateway-route))')
: "${gateway_paths:?make/checks.mk has no check-paths.gateway-route}"
if [ "$full" = true ] && [ "$heavy" = false ]; then echo "gateway_route=$(flag "$gateway_paths")"; else echo "gateway_route=false"; fi
if [ "${#jobs_json[@]}" -eq 0 ]; then echo "service_jobs=[]"; else echo "service_jobs=[$(IFS=,; echo "${jobs_json[*]}")]"; fi
