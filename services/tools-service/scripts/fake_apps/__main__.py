"""Serve the fake apps on https beside a dev stack and say how tools-service reaches them.

One certificate, made on the first start in the folder given and kept until it expires, names every host the fakes
answer as and doubles as the CA tools-service trusts for them (scripts/stack.sh bundles it into OPS_EGRESS_CA_FILE and
maps the names in OPS_EGRESS_RESOLVE). The apps listen on this machine's private address, which egress can list; the
control route listens on the loopback address only. `info.json` in the folder names the address and port for the stack
script, with no credential in it; the made-up Microsoft and Zendesk client secrets and the Confluence token are kept
beside it in `secrets.json` (mode 600), so a restart keeps the sign-ins a team already made valid for Confluence.

    python -m fake_apps .run/fake-apps
"""

from __future__ import annotations

import importlib
import json
import os
import secrets
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, cast

import uvicorn

from .systems import HOSTS, ZENDESK_HOST, SignIn, systems

PORT = int(os.environ.get("FAKE_APPS_PORT", "8747"))
CONTROL_PORT = int(os.environ.get("FAKE_APPS_CONTROL_PORT", "8748"))
LIB = Path(__file__).resolve().parents[4] / "docs" / "usecases" / "lib"
# The made-up secrets a folder keeps: Microsoft's client secret, Confluence's API token, Zendesk's client secret.
SECRETS = ("clientSecret", "confluenceToken", "zendeskSecret")


def certificate(folder: Path) -> tuple[Path, Path]:
    """The folder's certificate and key, made when there is none or it has expired."""
    cert, key = folder / "apps.crt", folder / "apps.key"
    current = cert.exists() and subprocess.run(
        ["openssl", "x509", "-noout", "-checkend", "0", "-in", str(cert)], check=False, capture_output=True
    ).returncode == 0  # fmt: skip
    if not current:
        names = ",".join(f"DNS:{h}" for h in HOSTS)
        # LibreSSL, the openssl of a Mac, writes the curve out in full unless told to name it, which a browser refuses.
        made = ["openssl", "req", "-x509", "-newkey", "ec", "-nodes", "-pkeyopt", "ec_paramgen_curve:prime256v1"]
        made += ["-pkeyopt", "ec_param_enc:named_curve"]
        made += ["-days", "30", "-subj", f"/CN={HOSTS[0]}", "-addext", f"subjectAltName={names}"]
        made += ["-addext", "basicConstraints=critical,CA:TRUE", "-keyout", str(key), "-out", str(cert)]
        subprocess.run(made, check=True, capture_output=True)
    return cert, key


def kept_secrets(folder: Path) -> dict[str, str]:
    """The made-up client secret and API token of this folder's fakes, made once."""
    path = folder / "secrets.json"
    held = cast(dict[str, str], json.loads(path.read_text())) if path.exists() else {}
    # A folder made before an app was added keeps its secrets and gains the new one.
    made = {name: held.get(name) or secrets.token_urlsafe(24) for name in SECRETS}
    if made != held:
        path.touch(mode=0o600)
        path.write_text(json.dumps(made))
    return made


def main() -> None:
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else ".run/fake-apps").resolve()
    folder.mkdir(parents=True, exist_ok=True)
    cert, key = certificate(folder)
    sys.path.insert(0, str(LIB))
    private_address: Any = importlib.import_module("fake_bank_https").private_address
    token_endpoint: Any = importlib.import_module("fake_token_endpoint").TokenEndpoint
    address = os.environ.get("FAKE_APPS_ADDRESS") or str(private_address())
    kept = kept_secrets(folder)
    login = cast(SignIn, token_endpoint(f"https://{HOSTS[0]}"))
    running = systems(
        login,
        address=address,
        ca_file=cert,
        client_secret=kept["clientSecret"],
        confluence_token=kept["confluenceToken"],
        # Zendesk signs in on its own pages, so ending one sign-in leaves the other.
        help_login=cast(SignIn, token_endpoint(f"https://{ZENDESK_HOST}")),
        zendesk_client_secret=kept["zendeskSecret"],
    )
    running.port = PORT
    (folder / "info.json").write_text(
        json.dumps({"owner": os.getpid(), "address": address, "port": PORT, "hosts": HOSTS, "range": running.range})
    )
    control = uvicorn.Server(
        uvicorn.Config(running.control_app(), host="127.0.0.1", port=CONTROL_PORT, log_level="warning")
    )
    threading.Thread(target=control.run, daemon=True).start()
    sys.stdout.write(f"fake apps: {', '.join(HOSTS)} at {address}:{PORT}; control on 127.0.0.1:{CONTROL_PORT}\n")
    sys.stdout.flush()
    uvicorn.run(
        running.app(), host=address, port=PORT, ssl_certfile=str(cert), ssl_keyfile=str(key), log_level="warning"
    )


if __name__ == "__main__":
    main()
