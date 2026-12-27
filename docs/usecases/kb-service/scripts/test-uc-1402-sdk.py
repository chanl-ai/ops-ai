# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1402 try a source's settings on one document before saving, sdk layer:
docs/usecases/kb-service/try-source-settings-on-one-document.md, steps 5 and 6, through the Python SDK in sdk/python and
the TypeScript SDK in sdk/typescript. Own kb-service; no model is asked."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
from usecase_harness import ROOT, check, finish, in_team, kb

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import OpsAI

RULES = "\n".join(
    f"<h2>Claim type {n}</h2><p>A claim of type {n} is settled within {n + 2} working days of the last receipt.</p>"
    for n in range(1, 7)
)
MENU = "Claims menu"
PAGE = f"<html><head><title>Claims</title></head><body><nav><a href='/c'>{MENU}</a></nav><main>{RULES}</main></body></html>"
SAVED = {"cleaning": {"furniture": False, "mainContent": False}, "ingest": {"strategies": ["structure"]}}
TRIED = {"cleaning": {"furniture": True}, "ingest": {"strategies": ["fixed"], "size": 100, "overlap": 0}}
TS_CHECK = """
import { OpsAI } from '%(sdk)s';
// The stack under test names the person by the team header alone, so the client brings its own fetch and no key.
const services = { kb: '%(kb)s' };
const ops = new OpsAI({ baseUrl: 'http://127.0.0.1', services, team: 'team_ops', fetch: (...args) => fetch(...args) });
const body = { itemId: '%(item)s', ...%(tried)s };
console.log(JSON.stringify(await ops.raw.kb.sources_preview_split({ path: { source_id: '%(source)s' }, body })));
"""


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-1402-sdk-") as tmp, kb(Path(tmp) / "files") as k:
        url = str(k.base_url).rstrip("/")
        team_http = httpx.Client(headers=in_team("team_ops"), timeout=60)
        ops = OpsAI.anonymous("http://127.0.0.1", services={"kb": url}, http=team_http)
        source = ops.knowledge.add_source("Claims", [], **SAVED)["id"]
        put = ops.knowledge.push(source, "claims.html", title="Claims", text=PAGE, mime="text/html")
        item = put["item"]["id"]
        seen = ops.raw.kb.sources_preview_split(source, {"itemId": item, **TRIED})
        check(
            "5 from Python, the settings tried make fewer chunks than now and the menu is named as removed",
            0 < seen["then"]["count"] < seen["now"]["count"]
            and [(r["rule"], r["text"]) for r in seen["removed"]["blocks"]] == [("furniture", MENU)],
            seen,
        )

        sdk = ROOT / "sdk" / "typescript"
        subprocess.run(["npx", "tsc", "-p", "tsconfig.json"], cwd=sdk, check=True, capture_output=True)
        script = TS_CHECK % {
            "sdk": (sdk / "dist" / "index.js").as_posix(),
            "kb": url,
            "item": item,
            "source": source,
            "tried": json.dumps(TRIED),
        }
        ran = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        check(
            "6 from TypeScript, the same reply",
            ran.returncode == 0 and json.loads(ran.stdout) == seen,
            ran.stdout[:600] or ran.stderr[-600:],
        )
    finish()


main()
