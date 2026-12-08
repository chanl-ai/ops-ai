"""One test per way the internet-facing lab can fail: the password gate, the input checks, and the job limits."""

from __future__ import annotations

import base64
import http.client
import json
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlencode

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import jobs
import server


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_WORK", str(tmp_path / "work"))
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def call(method, path, body=None, auth=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
        headers = {"Content-Type": "application/x-www-form-urlencoded"} if body is not None else {}
        if auth:
            headers["Authorization"] = "Basic " + base64.b64encode(auth.encode()).decode()
        c.request(method, path, body=body, headers=headers)
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read().decode(errors="replace")

    yield call
    srv.shutdown()


def test_desktop_design_pages_get_the_phone_stylesheet(lab, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_USER", "risk")
    monkeypatch.setenv("OPS_RISK_LAB_KEY", "correct-horse")
    status, _, body = lab("GET", "/risk-lab/split-view/index.html", auth="risk:correct-horse")
    assert status == 200 and body.count("/risk-lab/assets/narrow.css") == 1
    status, _, css = lab("GET", "/risk-lab/assets/narrow.css", auth="risk:correct-horse")
    assert status == 200 and "max-width: 600px" in css


@pytest.mark.parametrize("unset", ["OPS_RISK_LAB_USER", "OPS_RISK_LAB_KEY"])
def test_no_user_or_password_set_refuses_every_page(lab, monkeypatch, unset):
    monkeypatch.setenv("OPS_RISK_LAB_USER", "risk")
    monkeypatch.setenv("OPS_RISK_LAB_KEY", "correct-horse")
    monkeypatch.delenv(unset)
    assert lab("GET", "/risk-lab/", auth="risk:correct-horse")[0] == 503


def test_gate_asks_for_basic_auth_and_opens_with_the_user_and_password(lab, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_USER", "risk")
    monkeypatch.setenv("OPS_RISK_LAB_KEY", "correct-horse")
    for auth in (None, "risk:wrong", "other:correct-horse", "risk"):
        status, headers, _ = lab("GET", "/risk-lab/screens/overview.html", auth=auth)
        assert status == 401 and headers["WWW-Authenticate"] == 'Basic realm="Harborline risk lab"', auth
    status, headers, _ = lab("GET", "/risk-lab/__login/correct-horse")
    assert status == 401 and "Set-Cookie" not in headers
    status, _, body = lab("GET", "/risk-lab/", auth="risk:correct-horse")
    assert status == 200 and all(
        f'href="/risk-lab/{a}"' in body
        for a in (
            "screens/overview.html",
            "prototype/",
            "deck/",
            "generate",
            "split-view/document.html",
            "reading-bake-off/",
        )
    )


@pytest.mark.parametrize("ref", ["../../../etc/passwd", "data/../../../etc/passwd", "/etc/passwd", "data/../spec.yaml"])
def test_spec_data_paths_stay_in_the_sample_folder(tmp_path, monkeypatch, ref):
    monkeypatch.setenv("OPS_RISK_LAB_WORK", str(tmp_path))
    spec = jobs.SAMPLES["proposal"].read_text().replace("customer: data/customer.json", f"customer: {ref}")
    with pytest.raises(jobs.Refused) as e:
        jobs.run("proposal", spec)
    assert e.value.status == 400


def test_deck_image_outside_the_job_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_WORK", str(tmp_path))
    with pytest.raises(jobs.Refused):
        jobs.run("deck", '{"slides": [{"block": "picture", "image": "/etc/hostname"}]}')


def test_static_pages_refuse_paths_that_climb_out_of_their_folder(lab, tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_USER", "u")
    monkeypatch.setenv("OPS_RISK_LAB_KEY", "k")
    outside = tmp_path / "outside.html"
    outside.write_text("LEAK-static")
    climb = "../../lab/server.py"  # pages/screens/../../lab: a real file next to the folder, not inside it
    asked = {
        "plain ../": climb,
        "encoded ../": quote(climb, safe=""),
        "absolute": f"/{outside}",  # "screens//tmp/..": pathlib lets an absolute right-hand side replace the base
        "encoded absolute": quote(str(outside), safe=""),
    }
    got, bodies = {}, ""
    for case, ref in asked.items():
        status, _, body = lab("GET", f"/risk-lab/screens/{ref}", auth="u:k")
        got[case], bodies = status, bodies + body
    assert got == dict.fromkeys(asked, 404)
    assert "LEAK-static" not in bodies and "class Handler" not in bodies
    assert lab("GET", "/risk-lab/screens/overview.html", auth="u:k")[0] == 200


def test_downloads_refuse_paths_that_climb_out_of_the_job_output(lab, tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_USER", "u")
    monkeypatch.setenv("OPS_RISK_LAB_KEY", "k")
    job_id = "0123456789abcdef"
    job = tmp_path / "work" / job_id
    (job / "out").mkdir(parents=True)
    (job / "out" / "ok.html").write_text("fine")
    (job / "secret.html").write_text("LEAK-download")  # a downloadable suffix, so only the folder check can refuse it
    asked = {
        "plain ../": "../secret.html",
        "encoded ../": "..%2fsecret.html",
        "absolute": f"/{job / 'secret.html'}",
        "encoded absolute": quote(str(job / "secret.html"), safe=""),
    }
    got, bodies = {}, ""
    for case, ref in asked.items():
        status, _, body = lab("GET", f"/risk-lab/files/{job_id}/{ref}", auth="u:k")
        got[case], bodies = status, bodies + body
    assert got == dict.fromkeys(asked, 404)
    assert "LEAK-download" not in bodies
    status, _, body = lab("GET", f"/risk-lab/files/{job_id}/ok.html", auth="u:k")
    assert (status, body) == (200, "fine")


def test_sample_references_cannot_reach_a_real_file_outside_the_job(lab, tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_USER", "u")
    monkeypatch.setenv("OPS_RISK_LAB_KEY", "k")
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    (work / "leak.png").write_bytes(b"x")
    (work / "leak.json").write_text("{}")
    proposal = jobs.SAMPLES["proposal"].read_text()

    def deck(image: str) -> str:
        return json.dumps({"slides": [{"block": "picture", "image": image}]})

    asked = {
        # A job folder is work/<id>, so these name a real file one level above it; only the folder check refuses them.
        "deck image ../": ("deck", deck("../leak.png")),
        "proposal data ../": (
            "proposal",
            proposal.replace("customer: data/customer.json", "customer: data/../../leak.json"),
        ),
    }
    got = {}
    for case, (kind, text) in asked.items():
        status, _, body = lab("POST", "/risk-lab/generate", body=urlencode({"kind": kind, "input": text}), auth="u:k")
        got[case] = (status, "must name" in body)
    assert got == dict.fromkeys(asked, (400, True))


def test_input_over_64_kb_is_refused(lab, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_USER", "u")
    monkeypatch.setenv("OPS_RISK_LAB_KEY", "k")
    status, _, _ = lab("POST", "/risk-lab/generate", body="kind=loan&input=" + "a" * (64 * 1024 + 1), auth="u:k")
    assert status == 413


def test_second_job_waits_for_the_first(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_WORK", str(tmp_path))
    monkeypatch.setitem(jobs.PREPARE, "loan", lambda *_: [[sys.executable, "-c", "import time; time.sleep(3)"]])
    first = threading.Thread(target=jobs.run, args=("loan", "{}"))
    first.start()
    time.sleep(0.5)
    with pytest.raises(jobs.Refused) as e:
        jobs.run("loan", "{}")
    first.join()
    assert e.value.status == 429


def test_job_over_the_time_limit_is_killed_with_its_children(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_WORK", str(tmp_path))
    marker = tmp_path / "child-alive"
    child = f"import time, pathlib; time.sleep(3); pathlib.Path({str(marker)!r}).write_text('x')"
    parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(30)"
    monkeypatch.setitem(jobs.PREPARE, "loan", lambda *_: [[sys.executable, "-c", parent]])
    t0 = time.monotonic()
    r = jobs.run("loan", "{}", time_limit_s=1)
    assert not r.ok and "ran over" in r.log and time.monotonic() - t0 < 5
    time.sleep(3.5)
    assert not marker.exists()


def test_template_text_cannot_run_code(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_WORK", str(tmp_path))
    marker = tmp_path / "pwned"
    code = f"__import__('os').system('touch {marker}')"
    spec = (
        jobs.SAMPLES["proposal"]
        .read_text()
        .replace('title: "{{ facility.amount | money }} term loan"', f'title: "{{{{ {code} }}}}"\n    when: "{code}"')
    )
    r = jobs.run("proposal", spec)
    assert not r.ok and not r.files and not marker.exists()


def test_failed_job_message_names_no_server_path():
    log = (
        'Traceback (most recent call last):\n  File "/srv/build/docfill.py", line 3, in <module>\n'
        '    load("/srv/build/data/loan.json")\nValueError: invalid field in /srv/build/data/loan.json'
    )
    msg = jobs.plain_error(log)
    assert "loan.json" in msg and "/srv" not in msg


@pytest.mark.parametrize("kind", sorted(jobs.SAMPLES))
def test_each_shipped_sample_generates_files(kind, tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_WORK", str(tmp_path))
    r = jobs.run(kind, jobs.SAMPLES[kind].read_text())
    assert r.ok and r.files, f"{kind}: {jobs.plain_error(r.log)}"
