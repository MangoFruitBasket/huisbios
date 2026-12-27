"""The number of a release, see tools/version.py."""
from datetime import datetime

from tools.version import version


def test_version():
    now = datetime.fromisoformat("2026-12-27T12:00:00+00:00")
    run = lambda at, event="push": {"run_started_at": at, "event": event}
    before = [run("2026-12-26T18:06:35Z")]
    assert version([], now) == version(before, now) == "2026.12.27"
    # half past midnight in the Netherlands is still the day before in UTC
    today = [run("2026-12-26T23:30:00Z"), run("2026-12-27T01:17:25Z")]
    assert version(before + today[:1], now) == "2026.12.27.2"
    assert version(before + today, now) == "2026.12.27.3"
    assert version([run("2026-12-27T03:23:00Z", "schedule")], now) == "2026.12.27"       # the weekly test publishes nothing
    assert version(today, datetime.fromisoformat("2026-12-27T23:10:00+00:00")) == "2026.12.28"
