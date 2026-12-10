# experiments/risk-team

A prototype. No product code imports anything in this folder, and it imports no product code. The rules for every
experiment are in `../CLAUDE.md`; the page is `docs/background/risk-team-lab.md`.

- `lab/` is internet-facing behind one password. Keep its checks and run `uv run pytest -q experiments/risk-team/lab/tests`.
- The generators' own checks: `bash generators/deck-blocks/run_all.sh` (24) and `make -C generators/proposal-spec
  export-both prove` (39). Both need LibreOffice and Chromium, so run them in the staging image.
