"""One test per way the internet-facing lab can fail: the password gate, the input checks, and the job limits."""

from __future__ import annotations

import base64
import http.client
import sys
import threading
import time
from pathlib import Path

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


def test_failed_job_shows_one_sentence_without_traceback_or_paths():
    log = (
        'Traceback (most recent call last):\n  File "/home/build/x/docfill.py", line 3, in <module>\n'
        "    import docx\nModuleNotFoundError: No module named 'docx'"
    )
    msg = jobs.plain_error(log)
    assert "Traceback" not in msg and "/home/" not in msg and msg.endswith(".")
    assert "/srv/a/b.yaml" not in jobs.plain_error("ValueError: invalid field in /srv/a/b.yaml")


@pytest.mark.parametrize("kind", sorted(jobs.SAMPLES))
def test_each_shipped_sample_generates_files(kind):
    r = jobs.run(kind, jobs.SAMPLES[kind].read_text())
    assert r.ok and r.files, f"{kind}: {jobs.plain_error(r.log)}"
