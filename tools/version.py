"""The version of a release: its date, such as 2026.12.27, and 2026.12.27.2 for the second one that day.

Reads the earlier runs of the publishing workflow from stdin, as GitHub lists them. Only runs on main
that succeeded count: the weekly test on Monday doesn't publish, and neither does a release that failed.
    gh api ".../workflows/image.yml/runs?branch=main&status=success&per_page=100" | python tools/version.py
"""
import json
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

HOME = ZoneInfo("Europe/Amsterdam")


def version(runs: list[dict], now: datetime) -> str:
    today = now.astimezone(HOME).date()
    earlier = sum(r["event"] != "schedule" and datetime.fromisoformat(r["run_started_at"]).astimezone(HOME).date() == today for r in runs)
    return f"{today:%Y.%m.%d}" + (f".{earlier + 1}" if earlier else "")


if __name__ == "__main__":
    print(version(json.load(sys.stdin)["workflow_runs"], datetime.now(HOME)))
