"""scripts/lane_tools.py and lane.sh plant their own misses; this runs both so pytest and make test see them."""

import subprocess
from pathlib import Path

S = Path(__file__).resolve().parents[1]


def test_lane_tools_self_test():
    r = subprocess.run(
        ["python3", str(S / "lane_tools.py"), "--self-test"], capture_output=True, text=True, check=False
    )
    assert r.returncode == 0, r.stdout + r.stderr


def test_lane_self_test_no_links():
    r = subprocess.run(["bash", str(S / "lane.sh"), "--self-test"], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr
