"""Serve the fake bank on https as api.bank.test and print the two tools-service settings that reach it.

The certificate is self-signed for api.bank.test and doubles as the CA tools-service trusts (OPS_EGRESS_CA_FILE);
OPS_EGRESS_RESOLVE maps the name to this machine's private address and port, so the module's URL stays an ordinary
https one and passes the same egress checks a real bank's would. The private range still has to be on the egress list.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import uvicorn

HOST = "api.bank.test"
PORT = int(os.environ.get("FAKE_BANK_PORT", "8745"))


def private_address() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        address = str(s.getsockname()[0])
    finally:
        s.close()
    if not ipaddress.ip_address(address).is_private or address.startswith("127."):
        sys.exit(f"no private network address to serve on (found {address})")
    return address


def listen_address() -> str:
    """0.0.0.0 in a compose sidecar so the workspace reaches it as api.bank.test; otherwise this machine's private
    address, which egress will list (loopback is never listable)."""
    bind = os.environ.get("FAKE_BANK_BIND") or ""
    if bind in {"0.0.0.0", "::"}:
        return bind
    return private_address()


def needs_certificate(cert: Path) -> bool:
    """True when there is no certificate in the folder or it has expired. A folder outlives the process (a box's
    .run/fake-bank is kept across resets), and an expired certificate makes tools-service refuse the bank as "could not
    be reached (ConnectError)". One still in date is kept however little is left: tools-service reads the CA file once
    at boot, so a swap under a running stack is refused the same way. Renewing ahead of the end is box-setup.sh's job,
    which restarts the stack with it."""
    if not cert.exists():
        return True
    checked = subprocess.run(
        ["openssl", "x509", "-noout", "-checkend", "0", "-in", str(cert)], check=False, capture_output=True
    )
    return checked.returncode != 0


def main() -> None:
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else ".run/fake-bank").resolve()
    folder.mkdir(parents=True, exist_ok=True)
    cert, key = folder / "bank.crt", folder / "bank.key"
    if needs_certificate(cert):
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                # LibreSSL writes the curve out in full unless told to name it, which a browser refuses.
                "-pkeyopt",
                "ec_param_enc:named_curve",
                "-nodes",
                "-days",
                "30",
                "-subj",
                f"/CN={HOST}",
                "-addext",
                f"subjectAltName=DNS:{HOST}",
                "-addext",
                "basicConstraints=critical,CA:TRUE",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            check=True,
            capture_output=True,
        )
    address = listen_address()
    print(f"OPS_EGRESS_CA_FILE={cert}")
    print(f"OPS_EGRESS_RESOLVE={json.dumps({HOST: f'{address}:{PORT}'})}")
    print(f"egress: host {HOST}, range {address}/32", flush=True)
    uvicorn.run(
        "fake_bank.app:app", host=address, port=PORT, ssl_certfile=str(cert), ssl_keyfile=str(key), log_level="warning"
    )


if __name__ == "__main__":
    main()
