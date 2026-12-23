"""Render a Trivy ignore file from the reviewed advisory exception policy.

The single source of truth is .github/security/advisory-exceptions.json:
every Trivy ignore is scoped to the same package version (purl) and expires
on the same date, so an expired or stale exception fails `make trivy` too.
Output is JSON, which is valid YAML for `trivy --ignorefile *.yaml`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / ".github" / "security" / "advisory-exceptions.json"
PURL_TYPES = {"uv.lock": "pypi", "Cargo.lock": "cargo", "package-lock.json": "npm"}


def main() -> int:
    policy = json.loads(POLICY.read_text(encoding="utf-8"))
    entries = []
    for exc in policy["exceptions"]:
        purl_type = PURL_TYPES[Path(exc["lockfile"]).name]
        purl = f"pkg:{purl_type}/{exc['package']}@{exc['version']}"
        # Trivy names a finding by its CVE when it has one, else by GHSA/RUSTSEC ID.
        for advisory in [*exc["advisories"], *exc.get("cves", [])]:
            entries.append(
                {
                    "id": advisory,
                    "purls": [purl],
                    # The policy date is the last valid UTC day.
                    "expired_at": f"{exc['expires']}T23:59:59Z",
                    "statement": exc["reason"],
                }
            )
    json.dump({"vulnerabilities": entries}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
