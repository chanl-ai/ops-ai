# Sourced by entrypoint.sh and release.sh. Every service reads one database URL, OPS_DATABASE_URL, in SQLAlchemy's
# asyncpg form; a Fly Postgres attach writes DATABASE_URL as postgres://...?sslmode=disable. The query is dropped:
# asyncpg takes no sslmode, and the attached database is reached over Fly's private network.
if [ -z "${OPS_DATABASE_URL:-}" ] && [ -n "${DATABASE_URL:-}" ]; then
  url="${DATABASE_URL%%\?*}"
  export OPS_DATABASE_URL="postgresql+asyncpg://${url#*://}"
fi
# The risk lab's user and password are optional: unset, the lab refuses every request rather than stopping the host,
# which refuses to start while a variable processes.toml names is unset.
export OPS_RISK_LAB_USER="${OPS_RISK_LAB_USER:-}"
export OPS_RISK_LAB_KEY="${OPS_RISK_LAB_KEY:-}"
# The /risk-lab route is added to Caddy only on a machine that sets both, so every other install answers 404 there
# (deploy/fly/risk-lab.caddy).
if [ -n "$OPS_RISK_LAB_USER" ] && [ -n "$OPS_RISK_LAB_KEY" ]; then
  export OPS_PROXY_LAB_ROUTES=/app/deploy/fly/risk-lab.caddy
fi
# The model gateway (deploy/fly/model-gateway.caddy) is opened only on a machine that names the account its calls are
# charged to: models-service needs a tenant on every call and an outside caller is not trusted to pick one. Unset or
# empty, completions stay internal. An empty value would also leave the route's X-Tenant-Id line without a value.
if [ -n "${OPS_GATEWAY_ACCOUNT:-}" ]; then
  export OPS_PROXY_GATEWAY_ROUTES=/app/deploy/fly/model-gateway.caddy
fi
