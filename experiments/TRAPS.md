# Known traps: experiments

- A `${VAR}` in `deploy/fly/processes.toml` that is unset stops every process => default it in `deploy/fly/env.sh`.
