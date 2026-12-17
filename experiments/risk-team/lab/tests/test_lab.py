"""One test per way the internet-facing lab can fail: the password gate, the input checks, and the job limits."""

from __future__ import annotations

import base64
import html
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
    monkeypatch.setenv("OPS_RISK_LAB_FAIL_DELAY_S", "0")  # a failed sign-in otherwise waits half a second
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def call(method, path, body=None, auth=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
        headers = dict(headers or {})
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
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


GOOD = "analyst:correct-horse"
WRONG = "analyst:wrong-key-123"
HOME = "/risk-lab/"
LIMIT, LOCK_S = 3, 900
WINDOW_S = 60
ALL_LIMIT = 12  # OPS_RISK_LAB_MAX_FAILS_ALL: failures from all addresses together that lock out new callers
CAP = 10_000  # addresses each table may hold at most (docs/background/risk-team-lab.md)


class Clock:
    """Stands in for the time module inside server.py, so a test moves time by hand instead of waiting."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, _seconds: float) -> None:
        pass

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def signin(lab, monkeypatch):
    """The lab with a user and key set, a lock-out after LIMIT failures for LOCK_S seconds, and a clock to move."""
    monkeypatch.setenv("OPS_RISK_LAB_USER", "analyst")
    monkeypatch.setenv("OPS_RISK_LAB_KEY", "correct-horse")
    monkeypatch.setenv("OPS_RISK_LAB_MAX_FAILS", str(LIMIT))
    monkeypatch.setenv("OPS_RISK_LAB_LOCK_S", str(LOCK_S))
    clock = Clock()
    monkeypatch.setattr(server, "time", clock)
    return lab, clock


@pytest.fixture
def tries(monkeypatch):
    """A FailedTries on the injected clock, called directly: the table caps are only reached with more addresses than
    a test can send over HTTP before it runs out of local ports. The all-addresses limit is set as high as it goes,
    which server.py holds to TABLE_CAP, so a test that sends that many failures turns the overall lock on."""
    monkeypatch.setenv("OPS_RISK_LAB_MAX_FAILS", str(LIMIT))
    monkeypatch.setenv("OPS_RISK_LAB_MAX_FAILS_ALL", "1000000000")
    clock = Clock()
    monkeypatch.setattr(server, "time", clock)
    return server.FailedTries()


def ipv4_addresses(n: int) -> list[str]:
    return [f"10.{i >> 16 & 255}.{i >> 8 & 255}.{i & 255}" for i in range(n)]


def from_address(addr: str) -> dict[str, str]:
    return {"Fly-Client-IP": addr}  # what Fly's edge sends, and the only way a test names its caller


def test_wrong_key_is_refused_and_the_right_key_works_before_the_limit(signin):
    call, _ = signin
    for _ in range(LIMIT - 1):
        assert call("GET", HOME, auth=WRONG)[0] == 401
    assert call("GET", HOME, auth=GOOD)[0] == 200


def test_past_the_failure_limit_even_the_right_key_gets_429_with_retry_after(signin):
    call, _ = signin
    for _ in range(LIMIT):
        assert call("GET", HOME, auth=WRONG)[0] == 401
    status, headers, _ = call("GET", HOME, auth=GOOD)
    assert status == 429 and 0 < int(headers["Retry-After"]) <= LOCK_S + 1
    # The lock belongs to the address that failed; Fly's edge names the caller, so another caller still gets in.
    assert call("GET", HOME, auth=GOOD, headers={"Fly-Client-IP": "203.0.113.9"})[0] == 200


def test_right_key_works_again_when_the_lock_time_has_passed(signin):
    call, clock = signin
    for _ in range(LIMIT):
        call("GET", HOME, auth=WRONG)
    assert call("GET", HOME, auth=GOOD)[0] == 429
    clock.now += LOCK_S - 1
    assert call("GET", HOME, auth=GOOD)[0] == 429
    clock.now += 2
    assert call("GET", HOME, auth=GOOD)[0] == 200


def test_failed_sign_in_log_line_has_the_user_name_and_never_the_key(signin, capsys):
    call, _ = signin
    assert call("GET", HOME, auth=WRONG)[0] == 401
    err = capsys.readouterr().err
    line = next((ln for ln in err.splitlines() if "analyst" in ln), "")
    assert "127.0.0.1" in line
    assert "wrong-key-123" not in err and "correct-horse" not in err


def test_addresses_in_one_ipv6_64_share_one_count_and_get_locked(signin):
    call, _ = signin
    # A /64 is an ordinary single allocation and its holder picks the low 64 bits freely; here written three ways.
    same_64 = ["2001:db8::1", "2001:db8:0:0::2", "2001:db8:0:0:0:0:0:3"]
    assert len(same_64) == LIMIT
    for addr in same_64:
        assert call("GET", HOME, auth=WRONG, headers=from_address(addr))[0] == 401
    assert call("GET", HOME, auth=GOOD, headers=from_address("2001:db8::beef"))[0] == 429
    assert call("GET", HOME, auth=GOOD, headers=from_address("2001:db8:0:1::1"))[0] == 200  # the next /64 is unaffected


def test_an_ipv4_mapped_ipv6_address_counts_as_the_same_caller_as_its_ipv4_address(signin):
    call, _ = signin
    # The same client can reach the lab as 203.0.113.5 or as ::ffff:203.0.113.5; failures from both add up.
    plain, mapped = from_address("203.0.113.5"), from_address("::ffff:203.0.113.5")
    for i in range(LIMIT):  # alternating, so neither form reaches the limit on its own
        assert call("GET", HOME, auth=WRONG, headers=(plain, mapped)[i % 2])[0] == 401
    assert call("GET", HOME, auth=GOOD, headers=plain)[0] == 429
    assert call("GET", HOME, auth=GOOD, headers=mapped)[0] == 429
    assert call("GET", HOME, auth=GOOD, headers=from_address("203.0.113.6"))[0] == 200  # another caller is unaffected


def test_filling_the_table_with_other_addresses_keeps_a_count_building_toward_a_lock(tries):
    victim = "198.51.100.7"
    # The flood below turns the overall lock on. The victim is let past it, so only its own count can lock it.
    tries.succeeded(victim)
    for _ in range(LIMIT - 1):
        tries.failed(victim)
    for addr in ipv4_addresses(CAP + 2):  # one try each: more live addresses than the table holds
        tries.failed(addr)
    tries.failed(victim)
    assert tries.locked_for(victim) > 0


def test_count_table_stays_within_its_cap_when_callers_each_fail_once(tries, monkeypatch):
    # No caller here reaches a lock, so only the cap keeps a caller out of the count table. The table's size is not
    # visible through locked_for (a count is not a lock), so the test reads it. The all-callers limit goes back to its
    # default so that count resets every 100 failures instead of growing with every caller this loop adds.
    monkeypatch.delenv("OPS_RISK_LAB_MAX_FAILS_ALL")
    for addr in ipv4_addresses(CAP * 2):
        tries.failed(addr)
    assert len(tries._fails) <= CAP


def test_lock_table_stays_bounded_when_many_addresses_are_locked(tries, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_MAX_FAILS", "1")  # one failure locks, so every address below holds a lock
    # Each failure is older than this window when the next arrives, so the count over all addresses stays at one and its
    # lock never comes on. Were it on, every address would read as locked whatever the table holds.
    monkeypatch.setenv("OPS_RISK_LAB_FAIL_WINDOW_S", "0.001")
    offenders = ipv4_addresses(CAP + 500)
    for addr in offenders:
        tries.failed(addr)
        server.time.now += 0.002
    still_locked = sum(tries.locked_for(addr) > 0 for addr in offenders)
    assert CAP // 2 <= still_locked <= CAP  # bounded, and not by emptying the table when it fills


def fail_across_addresses(call, stop: int, start: int = 0) -> None:
    """Wrong keys numbered start..stop-1, LIMIT - 1 per address: no address reaches its own limit, so only the count
    over all addresses grows."""
    for n in range(start, stop):
        assert call("GET", HOME, auth=WRONG, headers=from_address(f"203.0.113.{n // (LIMIT - 1)}"))[0] == 401


def test_at_the_overall_limit_a_new_caller_is_refused_and_one_that_signed_in_is_not(signin, monkeypatch, capsys):
    call, _ = signin
    monkeypatch.setenv("OPS_RISK_LAB_MAX_FAILS_ALL", str(ALL_LIMIT))
    holder, stranger = from_address("203.0.113.200"), from_address("203.0.113.201")  # neither has ever failed
    fail_across_addresses(call, ALL_LIMIT - 1)
    assert call("GET", HOME, auth=GOOD, headers=holder)[0] == 200  # one failure short of the limit: nothing is refused
    fail_across_addresses(call, ALL_LIMIT, ALL_LIMIT - 1)
    status, headers, _ = call("GET", HOME, auth=GOOD, headers=stranger)
    assert status == 429 and 0 < int(headers["Retry-After"]) <= LOCK_S + 1
    assert call("GET", HOME, auth=GOOD, headers=holder)[0] == 200  # wrong tries from elsewhere cannot lock it out
    warnings = [ln for ln in capsys.readouterr().err.splitlines() if ln.startswith("risk-lab warning")]
    assert len(warnings) == 1  # one line when the lock starts, not one per refused request


def test_a_caller_that_sent_a_wrong_key_is_not_let_past_the_overall_lock_with_the_right_one(signin, monkeypatch):
    call, _ = signin
    monkeypatch.setenv("OPS_RISK_LAB_MAX_FAILS_ALL", str(ALL_LIMIT))
    typo = from_address("203.0.113.200")
    assert call("GET", HOME, auth=WRONG, headers=typo)[0] == 401  # the first of the ALL_LIMIT failures
    fail_across_addresses(call, ALL_LIMIT - 1)  # the overall lock is now on
    assert call("GET", HOME, auth=GOOD, headers=typo)[0] == 429  # only a right key sent before the lock earns a pass


def test_a_signed_in_caller_past_the_overall_lock_is_still_locked_by_its_own_wrong_tries(signin, monkeypatch):
    call, _ = signin
    monkeypatch.setenv("OPS_RISK_LAB_MAX_FAILS_ALL", str(ALL_LIMIT))
    holder = from_address("203.0.113.200")
    assert call("GET", HOME, auth=GOOD, headers=holder)[0] == 200
    fail_across_addresses(call, ALL_LIMIT)  # the overall lock is on
    for _ in range(LIMIT):  # the holder is let past it, so these are answered and counted against its own limit
        assert call("GET", HOME, auth=WRONG, headers=holder)[0] == 401
    status, headers, _ = call("GET", HOME, auth=GOOD, headers=holder)
    assert status == 429 and 0 < int(headers["Retry-After"]) <= LOCK_S + 1


def test_a_signed_in_caller_is_let_past_the_overall_lock_for_one_window_after_its_last_sign_in(signin, monkeypatch):
    call, clock = signin
    monkeypatch.setenv("OPS_RISK_LAB_MAX_FAILS_ALL", str(ALL_LIMIT))
    monkeypatch.setenv("OPS_RISK_LAB_FAIL_WINDOW_S", str(WINDOW_S))
    holder = from_address("203.0.113.200")
    assert call("GET", HOME, auth=GOOD, headers=holder)[0] == 200
    fail_across_addresses(call, ALL_LIMIT)
    for _ in range(2):  # each sign-in starts the window again: two steps outlast one window counted from the first
        clock.now += WINDOW_S - 1
        assert call("GET", HOME, auth=GOOD, headers=holder)[0] == 200
    clock.now += WINDOW_S + 1
    status, headers, _ = call("GET", HOME, auth=GOOD, headers=holder)
    assert status == 429 and 0 < int(headers["Retry-After"]) <= LOCK_S + 1


POSITIVE_SETTINGS = (
    "OPS_RISK_LAB_LOCK_S",
    "OPS_RISK_LAB_FAIL_WINDOW_S",
    "OPS_RISK_LAB_MAX_FAILS",
    "OPS_RISK_LAB_MAX_FAILS_ALL",
)
UNUSABLE = ("-1", "nan", "inf", "twelve-seconds")
# A limit of 0 or less locks every sign-in or none, and nan or inf never trips. A delay of 0 is allowed (the lab
# fixture starts the server on it), so it is not listed.
REFUSED_SETTINGS = [(n, v) for n in POSITIVE_SETTINGS for v in ("0", *UNUSABLE)]
REFUSED_SETTINGS += [("OPS_RISK_LAB_FAIL_DELAY_S", v) for v in UNUSABLE]


@pytest.mark.parametrize(("name", "value"), REFUSED_SETTINGS)
def test_the_lab_does_not_start_on_a_setting_that_is_not_a_usable_number(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as stop:
        server.make_server(0)
    message = str(stop.value)
    assert name in message
    assert value not in message  # the value may be a secret pasted into the wrong setting


@pytest.mark.parametrize("value", ["1e9", "nan", "inf"])
@pytest.mark.parametrize("name", ["OPS_RISK_LAB_MAX_FAILS", "OPS_RISK_LAB_MAX_FAILS_ALL"])
def test_a_limit_too_high_to_reach_or_not_a_number_still_locks(tries, monkeypatch, name, value):
    # A FailedTries is built here without make_server, so a nan or inf reaches it as it would from the environment.
    monkeypatch.setattr(server, "TABLE_CAP", 50)  # both limits are held to it; a small one keeps the loops short
    monkeypatch.setenv(name, value)
    for addr in ipv4_addresses(50):  # one failure each: no caller reaches its own limit, only the overall one can lock
        tries.failed(addr)
    assert tries.locked_for("198.51.100.1") > 0  # a caller that has not failed and never signed in
    holder = "198.51.100.2"
    tries.succeeded(holder)  # let past the overall lock, so only the holder's own count can lock it
    for _ in range(50):
        tries.failed(holder)
    assert tries.locked_for(holder) > 0


def test_failures_older_than_the_window_stop_counting_toward_the_overall_limit(signin, monkeypatch):
    call, clock = signin
    monkeypatch.setenv("OPS_RISK_LAB_MAX_FAILS_ALL", str(ALL_LIMIT))
    monkeypatch.setenv("OPS_RISK_LAB_FAIL_WINDOW_S", str(WINDOW_S))
    newcomer = from_address("203.0.113.200")  # has never failed, so only the count over all addresses can refuse it
    for n in range(ALL_LIMIT - 1):  # LIMIT - 1 per address: no address reaches its own limit
        call("GET", HOME, auth=WRONG, headers=from_address(f"203.0.113.{n // (LIMIT - 1)}"))
    clock.now += WINDOW_S + 1
    # With the window working this is the first failure the overall count holds; without it, the ALL_LIMIT-th.
    call("GET", HOME, auth=WRONG, headers=from_address("203.0.113.100"))
    assert call("GET", HOME, auth=GOOD, headers=newcomer)[0] == 200


def test_failures_older_than_the_window_stop_counting(signin, monkeypatch):
    call, clock = signin
    monkeypatch.setenv("OPS_RISK_LAB_FAIL_WINDOW_S", str(WINDOW_S))
    within, past = from_address("203.0.113.10"), from_address("203.0.113.11")
    for _ in range(LIMIT - 1):
        call("GET", HOME, auth=WRONG, headers=within)
    clock.now += WINDOW_S - 1
    call("GET", HOME, auth=WRONG, headers=within)
    assert call("GET", HOME, auth=GOOD, headers=within)[0] == 429  # the earlier failures still counted
    for _ in range(LIMIT - 1):
        call("GET", HOME, auth=WRONG, headers=past)
    clock.now += WINDOW_S + 1
    assert call("GET", HOME, auth=WRONG, headers=past)[0] == 401
    assert call("GET", HOME, auth=GOOD, headers=past)[0] == 200  # they have aged out, so this is the first


def test_failed_sign_in_waits_the_configured_delay_and_a_good_one_does_not(signin, monkeypatch):
    call, clock = signin
    slept: list[float] = []
    monkeypatch.setattr(clock, "sleep", slept.append)
    monkeypatch.setenv("OPS_RISK_LAB_FAIL_DELAY_S", "0.7")
    assert call("GET", HOME, auth=WRONG)[0] == 401
    assert call("GET", HOME, auth=GOOD)[0] == 200
    assert slept == [0.7]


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


def test_a_request_http_server_itself_refuses_gets_one_fixed_sentence(lab):
    # There is no do_BREW, so http.server itself answers 501 and, unless overridden, names the method in its page.
    status, _, body = lab("BREW", "/risk-lab/")
    assert (status, body) == (501, "The risk lab could not handle that request.")


def test_a_refused_input_shows_a_fixed_sentence_not_the_reason_it_was_refused(lab, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_USER", "u")
    monkeypatch.setenv("OPS_RISK_LAB_KEY", "k")
    # The reason lists the sample files on the server. The page hands the input back in its text box, so a file name
    # alone proves nothing; the whole reason is what must be missing.
    spec = jobs.SAMPLES["proposal"].read_text().replace("customer: data/customer.json", "customer: data/zz-gone")
    with pytest.raises(jobs.Refused) as reason:  # what the log gets
        jobs.run("proposal", spec)
    status, _, body = lab("POST", "/risk-lab/generate", body=urlencode({"kind": "proposal", "input": spec}), auth="u:k")
    assert status == 400 and "Not run" in body
    assert html.escape(str(reason.value)) not in body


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


def test_failed_job_message_is_fixed_text_that_names_no_server_file():
    # Library and generator text goes to the server log; the page gets one sentence per case, so no path or file name
    # from the server can reach a visitor.
    log = (
        'Traceback (most recent call last):\n  File "/srv/build/docfill.py", line 3, in <module>\n'
        '    load("/srv/build/data/loan.json")\nValueError: invalid field in /srv/build/data/loan.json'
    )
    assert jobs.plain_error(log) == "The generator stopped. Check the input and try again."


@pytest.mark.parametrize("kind", sorted(jobs.SAMPLES))
def test_each_shipped_sample_generates_files(kind, tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_RISK_LAB_WORK", str(tmp_path))
    r = jobs.run(kind, jobs.SAMPLES[kind].read_text())
    assert r.ok and r.files, f"{kind}: {r.log[-800:]}"


def test_a_docker_without_the_converter_image_leaves_the_loan_sample_a_docx_with_no_pdf(tmp_path, monkeypatch):
    # A hosted runner has docker but not ops-ai-converter:dev: `docker run` tries a pull and exits 125, which failed the
    # whole job instead of skipping the PDF. The job's PATH is fixed, so the stand-in docker goes in through _child_env.
    # The PATH holds only the stand-in, so a soffice on the host cannot answer before docker is asked.
    fake = tmp_path / "bin"
    fake.mkdir()
    docker = fake / "docker"
    docker.write_text('#!/bin/sh\necho "$*" >> "$DOCKER_LOG"\n[ "$1 $2" = "image inspect" ] && exit 1\nexit 125\n')
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    child_env = jobs._child_env
    monkeypatch.setattr(jobs, "_child_env", lambda job: {**child_env(job), "PATH": str(fake), "DOCKER_LOG": str(log)})
    monkeypatch.setenv("OPS_RISK_LAB_WORK", str(tmp_path / "work"))
    r = jobs.run("loan", jobs.SAMPLES["loan"].read_text())
    assert r.ok, r.log[-800:]
    assert [Path(f).suffix for f in r.files] == [".docx"], r.files
    asked = log.read_text().splitlines() if log.exists() else []
    assert len(asked) == 1 and asked[0].startswith("image inspect "), f"docker was asked: {asked}"
