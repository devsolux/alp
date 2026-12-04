"""Accumulate GitHub clone traffic into .github/clone-stats/.

Replaces the former daily track-clones.yml cron. GitHub only keeps 14 days of
traffic, so run this at least weekly (the launchd job does). It writes the
files only; commit them when you like. Needs `gh` authenticated with push
access to the repository. Set ALP_GITHUB_REPO=owner/name to override the
repository detected from the git remote.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATS = ROOT / ".github" / "clone-stats"


def repo_slug() -> str:
    if slug := os.environ.get("ALP_GITHUB_REPO"):
        return slug
    try:
        return subprocess.run(
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(
            "clone-stats: cannot detect the repository; "
            "set ALP_GITHUB_REPO=owner/name\n" + exc.stderr
        ) from exc


def main() -> int:
    slug = repo_slug()
    traffic = json.loads(
        subprocess.run(
            ["gh", "api", f"repos/{slug}/traffic/clones"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )

    data_path = STATS / "clone-data.json"
    accumulated = (
        json.loads(data_path.read_text(encoding="utf-8")) if data_path.exists() else {}
    )
    daily = accumulated.get("daily", {})
    # Keyed by date so repeated runs never double-count.
    for entry in traffic.get("clones", []):
        daily[entry["timestamp"][:10]] = entry["count"]

    total = sum(daily.values())
    accumulated["daily"] = dict(sorted(daily.items()))
    accumulated["total_clones"] = total
    now = datetime.now(UTC)
    accumulated["last_updated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    badge = {
        "schemaVersion": 1,
        "label": "Git Clones",
        "message": f"{total:,}",
        "color": "green",
        "namedLogo": "git",
    }

    STATS.mkdir(parents=True, exist_ok=True)
    for path, payload in ((data_path, accumulated), (STATS / "badge.json", badge)):
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"clone-stats: {total:,} total clones across {len(daily)} days ({slug})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
