#!/usr/bin/env bash
# Prints what ci.yml runs for the changes since <base sha>, as key=value lines; the suites come from verify-changed.sh's
# plan so CI and a local run pick the same ones. Keys: full, services, packages (JSON lists), console, docs, scripts, code, usecases, mssql,
# service_jobs (the service matrix: one job per service, or per test shard and its checks for the long suites), release,
# cache_keys and reused (the result cache, scripts/ci_cache.py: the key each service job stores its result under, and the jobs
# dropped because a green result exists, each with the URL of the run that stored it).
# A push to rc/* or hotfix/* (GITHUB_REF) is always a full plan with release=true: the impact plan once skipped
# jobs on such a push and let a failure reach develop untested. ci.yml then also runs `checks` and release-proof.
# A push to develop is a full plan (release=false) or none, whatever its paths: the queue and a pull request plan by
# path, so a change that only another suite catches (a service change that breaks a script test) is first checked here,
# before staging deploys it. scripts/ci_clock.py says which (CI_NOT_DUE=true plans nothing): the full one goes by the
# clock, not by every merge. Besides that, only a pull request or queue group that changes nothing against its base
# (CI_TRIVIAL) plans nothing.
# heavy=false on a pull request (unless CI_FULL=true): the slow jobs (a full plan's repo, release-proof) then wait for the merge queue, which runs them before anything reaches develop, and full runs of develop.
# mssql=false and, unless the change frees use cases, edits them or gives them a layer, usecases=false on a pull request and a queue group (unless CI_FULL=true): the use-case shards and the SQL Server copies (store-mssql) run on a full run of develop, in the nightly (use cases) and by hand.
# The repo job's checks part is `make checks`, so a full plan with heavy=false runs it as ci.yml's `checks` job instead: that job's `if` reads full and heavy, and exactly one of the two runs the list on any plan, except a push to rc/* or hotfix/* (release=true), where the `checks` job's release term and the repo job's checks part both run it.
# repo_jobs is the repo job's matrix: one entry per suite of the full plan outside the services, plus the check list,
# the script tests and the SDK/changelog checks, so they run side by side. A narrow plan holds sdk for a
# change of sdk/ or of a file outside it that its generator or tests read, pool-deploy for a migration,
# and pool-store for one of models-service.
# A full plan runs what `make verify` runs, spread over jobs: every service of its suite list (make/python.mk,
# VERIFY_POOL) in the service matrix, and the rest of python-verify, sdk-verify and changelog-verify in one job.
set -euo pipefail
base=${1:?usage: ci-plan.sh <base sha | file of changed paths>}
cd "$(git rev-parse --show-toplevel)"
# CI_TRIVIAL=true (ci.yml, from scripts/ci_trivial.py: the pull request changes no file against its base) plans nothing
# for a pull request or a queue group, so a pull request that changes nothing is green in about a minute.
trivial=false
case "${GITHUB_EVENT_NAME:-}" in pull_request | merge_group) [ "${CI_TRIVIAL:-}" = true ] && trivial=true ;; esac
[ "${GITHUB_EVENT_NAME:-}/${GITHUB_REF:-}/${CI_NOT_DUE:-}" != push/refs/heads/develop/true ] || trivial=true
if [ "$trivial" = true ] && [ "${CI_FULL:-}" != true ]; then
  for k in full heavy release console docs scripts code checklist mssql store usecases usecases_own; do echo "$k=false"; done
  for k in repo_jobs services packages service_jobs mssql_jobs; do echo "$k=[]"; done
  echo "cache_keys={}"
  echo "reused={}"
  echo "repo_pool="
  echo "usecase_shards=[1]"
  echo "usecase_of=1"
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
# The long suites run as test shards (scripts/test_shard.py) beside one job for their lint, types and gates. How many
# follows the seconds table (PART_SECONDS and MAX_PARTS there), so nobody edits a count.
SHARDED=(agents-service kb-service platform-service tools-service)
# These share one job (one checkout, setup and database), run one after the other with a result line each, about 7
# minutes together (measured 2026-12: models 5, files 1.5, runner under 1). documents-service takes 6 to 9 alone.
SHORT=(files-service models-service runner-service)
jobs_json=(); short=()
for svc in ${services[@]+"${services[@]}"}; do
  n=0
  if [[ " ${SHARDED[*]} " == *" $svc "* ]]; then n=$(python3 scripts/test_shard.py --parts "services/$svc/tests"); fi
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
  for p in ${rest[@]+"${rest[@]}"} "checks 1/2" "checks 2/2" "scripts 1/2" "scripts 2/2" sdk; do
    repo_json+=("{\"part\":\"$p\"}")
  done
elif [ "$(flag '^(sdk/|services/[^/]+/openapi\.json$|docs/sdk/upgrading\.md$|services/platform-service/seed/(dev-roles|people)\.json$)')" = true ]; then
  # The SDKs' own tests, on a pull request and in the queue: they run in no other job, and an SDK change that broke them
  # was first seen on a full run of develop. The documents are what the SDKs are generated from; the page and the two
  # seed files are read by the Python tests.
  repo_json+=('{"part":"sdk"}')
fi
# deploy/database/tests builds every service's chain, and no other job runs it. packages/ops_store reads one real chain,
# models-service's (test_schema_version.py); its suite runs in `test packages` only when the package itself is planned.
if [ "$full" != true ]; then
  if [ "$(flag '(^|/)migrations/')" = true ]; then repo_json+=('{"part":"pool-deploy"}'); fi
  if [ "$(flag '^services/models-service/migrations/')" = true ]; then repo_json+=('{"part":"pool-store"}'); fi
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
  # use case imports, so the console job type-checks it; the masker's token list is read from its source by the console's
  # masked-values test, which fails there when a token has no word.
  echo "console=$(flag '^(apps/|sdk/|packages/usecase-runner/|packages/ops_pii/)')"
  # The docs job also runs the docs app's checks (check:links), which read the nav and the changelog fragments, and the
  # guide check, which looks up every make target a guide names: of the make files under make/, only checks.mk plans no
  # full suite. A service's own Makefile plans that service alone, without this check.
  echo "docs=$(flag '(\.md$|^docs/|^apps/docs/|^changelog/|^make/checks\.mk$)')"
fi
# The script tests read ci.yml (test_ci_plan.py), so a workflow change runs them too; they also hold the parity and
# guard tests of docs/usecases/lib (test_usecase_deployed_guard.py), and they copy files out of deploy/fly and
# deploy/images (test_stg_prototype.py takes staging/apps.py and the chain list), so a change there runs them too: one
# of deploy/fly/staging/apps.py alone merged with the script tests skipped and broke develop. They also drive the hooks,
# the actions, the make files and the SQL Server runners (deploy/database/mssql_), and read the install files (install.sh,
# deploy/install, deploy/compose, deploy/release and the image names in docs/deploy/security-scanning.md) and the config
# files named here from the repository itself, and they build, install and use the Python SDK with the plugin library
# (test_python_packages_check.py).
read='quarantine\.json|review-levels\.txt|docs-public-paths\.txt|ci-cache-settings\.json'
scripts=$(flag "^(scripts/|sdk/|packages/ops_plugin_sdk/|\.github/|\.githooks/|make/|Makefile\$|docs/usecases/lib/|deploy/(fly|images|install|compose|release)/|deploy/database/mssql_|install\.sh\$|docs/deploy/security-scanning\.md\$|config/($read)\$)")
echo "scripts=$scripts"
# code=false for a change of documents only (markdown or docs/): the code jobs skip, while the checks job (checklist
# below), the leak scan and the docs job still run. A use-case script or the harness under docs/usecases is code: the checks job lints
# it and runs make checks' usecase-outputs rule, which the docs job does not.
code=false
if [ "$full" = true ] || grep -vqE '(\.md$|^docs/)' <<<"$changed" \
  || grep -qE '^docs/usecases/.*\.(py|mjs|js|ts|sh)$' <<<"$changed"; then code=true; fi
echo "code=$code"
# checklist=true runs the `checks` job (make checks, the list the queue runs) on any change, documents only included:
# entries read Markdown and docs/ (known-traps reads CLAUDE.md, md-images reads every page), so a documents-only pull
# request that skipped them met their first failure in the merge queue.
if grep -qE '.' <<<"$changed" || [ "$full" = true ]; then echo "checklist=true"; else echo "checklist=false"; fi
# The use-case shards and the SQL Server copies are the heaviest jobs, so a pull request and a queue group plan
# neither, with one exception (CI_FULL=true, a pull request titled [ci full] or labelled ci:full, asks for both by hand).
# The exception: a change that frees a use case from config/quarantine.json, edits its script, its page or a helper
# its script reads, or whose row in docs/usecases/README.md is new or gains a layer, runs exactly those (usecases_own=true, `ci_usecases.py pick --own`), since nothing else runs them before the merge.
# A full run of develop and the nightly's own use-case run still run the rest, so a red there first shows on that run,
# which holds the staging deploy. golden-ddl (the store key below) and the service tests stay on the queue.
light=false
case "${GITHUB_EVENT_NAME:-}" in pull_request | merge_group) [ "${CI_FULL:-}" = true ] || light=true ;; esac
# A pull request's own cases take one runner for every 12 (three at a time, under a minute each to boot), four at most,
# so they hold few of the jobs the merge queue waits for; every other run keeps four.
usecases=$code
own=false
of=4
if [ "$light" = true ]; then
  picked=""
  # Only a path `pick --own` can read a case from.
  if grep -qE '^(config/quarantine\.json$|docs/usecases/|packages/usecase-bdd/features/)' <<<"$changed"; then
    if [ -f "$base" ]; then from=(--paths "$base"); else from=(--base "$base"); fi
    picked=$(python3 scripts/ci_usecases.py pick --own "${from[@]}")
  fi
  if [ -n "$picked" ]; then
    own=true
    of=$((($(wc -l <<<"$picked") + 11) / 12))
    if [ "$of" -gt 4 ]; then of=4; fi
  fi
  usecases=$own
fi
echo "usecases=$usecases"
echo "usecases_own=$own"
echo "usecase_shards=[$(seq -s, 1 "$of" | sed 's/,$//')]"
echo "usecase_of=$of"
# The SQL Server job runs the store, kit and identity suites and, per service, route tests that reach the database too
# (platform-service's policies and reply pins among them), so where it runs, any service, package or database script
# change runs it; documents, the console, the SDK and scripts alone do not.
if [ "$light" = true ]; then mssql=false; elif [ "$full" = true ]; then mssql=true; else mssql=$(flag '^(services/|packages/|deploy/database/)'); fi
echo "mssql=$mssql"
# Its matrix: one entry per unit of scripts/mssql-store-tests.json (the shared packages, each service), all of them
# whenever the job runs; they run side by side, each with its own SQL Server.
if [ "$mssql" = true ]; then echo "mssql_jobs=$(python3 scripts/mssql_store_tests.py units)"; else echo "mssql_jobs=[]"; fi
# store: what compiles into a golden SQL Server file under deploy/database/golden/mssql, which ci.yml's golden-ddl job
# checks. A service's store/ and migrations/, packages/ops_store and deploy/database, plus the chain list and the packages
# a chain hosts besides its own service (HOSTED in deploy/database/models.py: the engine's store tables and the
# checkpointer's tables, which agents-service's chain migrates). Add a path here when HOSTED gains a package.
echo "store=$(flag '^services/[^/]+/(.+/)?store/|(^|/)migrations/|^packages/ops_store/|^deploy/database/|^deploy/images/chains$|^packages/ops_engine/src/ops_engine/store/|^packages/ops_checkpointer/src/ops_checkpointer/tables\.py$')"
# The result cache (scripts/ci_cache.py) prints service_jobs, cache_keys (the key each job stores its result under when it
# passes in the queue or on develop) and reused. A pull request, a queue group and a push to develop drop a service job whose
# key (the whole tree but the paths no job reads, and the job's declared settings) has a green result (CI_CACHE_LOOKUP=gh
# in ci.yml, CI_CACHE_DIR in the tests): a pull request on develop's,
# the others on develop's and the queue's. A release branch and CI_FULL=true read nothing and run every job planned. A job
# reading a setting it does not declare in config/ci-cache-settings.json runs with no key.
if [ "${#jobs_json[@]}" -eq 0 ]; then service_json='[]'; else service_json="[$(IFS=,; echo "${jobs_json[*]}")]"; fi
python3 scripts/ci_cache.py jobs "$service_json"
