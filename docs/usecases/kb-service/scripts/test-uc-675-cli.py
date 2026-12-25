# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-675 a website source keeps a knowledge base current, cli layer: docs/usecases/kb-service/a-website-source-keeps-
a-knowledge.md, story S8 (steps 21-23). A developer makes a website source with `opsai kb add-source`, giving a yes/no
input and a number with `--value`; each reaches the service in the type the website source declares, so the source is
accepted and its sync stops at the page cap. The website plugin (opsai.web, from the ops-ai-plugins checkout beside
this one, or OPS_PLUGINS_REPO) runs in tools-service against a help site served on this machine; no model is called."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fake_help_site import help_site
from usecase_harness import ROOT, TOOLS_PORT, check, data, dev_user, finish, in_team, kb, tools

OWNER = "maya@harborpine.example"
# kb-service's dev caller acts in team_ops; the plugin is turned on for that team.
OPS = in_team("team_ops")
SECURITY = dev_user("Nadia Petrov", team="team_security")
PLUGINS_REPO = Path(os.environ.get("OPS_PLUGINS_REPO", str(ROOT.parent / "ops-ai-plugins")))
WEB_PLUGIN = PLUGINS_REPO / "plugins" / "web" / "src" / "ops_plugin_web"
PLUGINS = {"OPS_PLUGIN_PATHS": json.dumps([str(WEB_PLUGIN)])}
# The cap the source is made with: the help site has more pages than this, so a sync that reads it as a number stops.
CAP = 2


def main() -> None:
    if not WEB_PLUGIN.is_dir():
        raise SystemExit(f"FAIL the website plugin is not at {WEB_PLUGIN}; set OPS_PLUGINS_REPO")
    with (
        tempfile.TemporaryDirectory(prefix="uc-675-cli-") as tmp,
        help_site() as site,
        tools(settings={**site.settings, **PLUGINS}) as gw,
        kb(Path(tmp) / "files", env={**PLUGINS, "OPS_TOOLS_URL": f"http://127.0.0.1:{TOOLS_PORT}"}) as k,
    ):
        # Setup the command line has no verb for: an admin lets the site's address out and turns the app on.
        data(gw.post("/v1/egress/ranges", json={"value": site.range, "note": "uc-675 help site"}, headers=SECURITY))
        data(gw.post("/v1/egress/hosts", json={"value": "help.northbank.test", "note": "uc-675"}, headers=SECURITY))
        data(gw.put("/v1/apps/plugin:opsai.web/team", json={"enabled": True}, headers=OPS))

        config = Path(tempfile.mkdtemp(dir=tmp)) / "ops-config.json"
        kb_url = str(k.base_url).rstrip("/")
        profile = {"baseUrl": "http://127.0.0.1", "team": "team_ops", "anonymous": True, "services": {"kb": kb_url}}
        config.write_text(json.dumps({"profiles": {"local": profile}, "current": "local"}))
        env = {**os.environ, "OPS_CONFIG": str(config)}
        env.pop("VIRTUAL_ENV", None)

        def opsai(*args: str) -> tuple[int, Any, str]:
            """The exit status, the JSON printed (when the command passed) and the last of what went to stderr."""
            argv = ["uv", "run", "--quiet", "--project", str(ROOT / "sdk" / "python"), "opsai", "kb", *args, "--json"]
            ran = subprocess.run(argv, env=env, capture_output=True, text=True, check=False, timeout=300)
            body = json.loads(ran.stdout) if ran.returncode == 0 and ran.stdout.strip() else {}
            return ran.returncode, body, " / ".join(ran.stderr.strip().splitlines()[-2:])

        def website(name: str, base: str, *values: str) -> tuple[int, Any, str]:
            given = [word for value in values for word in ("--value", value)]
            return opsai("add-source", name, "--kb", base, "--plugin", "opsai.web", "--source", "site", *given)

        _, base, _ = opsai("create", "Help centre", "--owner", OWNER)
        kb_id = str(base.get("id"))
        start = f"start={site.base}/"
        code, made, err = website("Help site", kb_id, start, "follow_links=true", f"max_pages={CAP}", "rate=20")
        _, shown, _ = opsai("source", str(made.get("id")))
        held = (shown.get("config") or {}).get("values") or {}
        check(
            "21 opsai kb add-source makes a website source whose yes/no and number inputs keep their types",
            code == 0
            and held.get("follow_links") is True
            and held.get("max_pages") == CAP
            and held.get("rate") == 20
            and held.get("start") == [f"{site.base}/"],
            {"exit": code, "stderr": err, "values": held},
        )

        _, run, sync_err = opsai("sync", str(made.get("id")))
        _, items, _ = opsai("items", str(made.get("id")))
        check(
            "22 the sync follows links and stops at the page cap the command gave as a number",
            run.get("status") == "success"
            and (run.get("counts") or {}).get("upserted") == CAP
            and isinstance(items, list)
            and len(items) == CAP,
            {"run": {k: run.get(k) for k in ("status", "counts", "errors")}, "items": len(items), "stderr": sync_err},
        )

        _, before, _ = opsai("sources")
        code2, _, err2 = website("Broken site", kb_id, start, "max_pages=many")
        _, after, _ = opsai("sources")
        check(
            "23 a value that is not of its input's type is refused with the input named, and no source is made",
            code2 != 0
            and "max_pages" in err2
            and isinstance(before, list)
            and [s["id"] for s in before] == [s["id"] for s in after],
            {"exit": code2, "stderr": err2, "sources": [s.get("name") for s in after]},
        )
    finish()


main()
