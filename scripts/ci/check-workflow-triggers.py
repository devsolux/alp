"""Fail if a GitHub Actions workflow can run outside a release.

Local-first CI policy: builds, tests, scans and scheduled checks run on the
developer's machine (`make ci`, `make security`, `make audit`). Workflows may
only trigger on version-tag pushes or manual dispatch (or be reusable
workflows called by those). Dependabot is disabled; dependency checks run
locally with `make audit`.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
ALLOWED_EVENTS = {"push", "workflow_dispatch", "workflow_call"}
ALLOWED_PUSH_FILTERS = {"tags", "tags-ignore"}


def triggers(doc: dict) -> dict:
    # YAML 1.1 parses a bare `on:` key as boolean True.
    on = doc.get("on", doc.get(True))
    if on is None:
        return {}
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return dict.fromkeys(on)
    return on


def main() -> int:
    errors: list[str] = []
    for name in ("dependabot.yml", "dependabot.yaml"):
        if (ROOT / ".github" / name).exists():
            errors.append(
                f".github/{name}: Dependabot is disabled; run `make audit` locally"
            )

    paths = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    for path in paths:
        rel = path.relative_to(ROOT)
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        events = triggers(doc)
        if not events:
            errors.append(f"{rel}: no `on:` triggers found")
        for event, cfg in events.items():
            if event not in ALLOWED_EVENTS:
                errors.append(
                    f"{rel}: trigger `{event}` is not allowed; workflows are "
                    "release-only (tag push or workflow_dispatch)"
                )
            elif event == "push":
                cfg = cfg or {}
                extra = sorted(set(cfg) - ALLOWED_PUSH_FILTERS)
                if not cfg.get("tags") or extra:
                    errors.append(
                        f"{rel}: `push` may only filter on tags "
                        f"(found: {', '.join(sorted(cfg)) or 'no filters'})"
                    )

    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    if errors:
        return 1
    print(f"workflow triggers: {len(paths)} workflow(s) are release-only")
    return 0


if __name__ == "__main__":
    sys.exit(main())
