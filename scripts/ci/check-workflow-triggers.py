"""Fail if a GitHub Actions workflow can run for anything but a release or a deployment.

The only triggers are a pushed tag (`tags: ['v*']`) and a manual start. A workflow that
the release workflow calls may use `workflow_call`. Every other check runs on the
developer's machine: `make ci`, `make security` and `make audit`. Dependabot is off.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
ALLOWED_EVENTS = {"push", "workflow_dispatch", "workflow_call"}
ALLOWED_PUSH = {"tags": ["v*"]}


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
            errors.append(f".github/{name}: Dependabot is off; use `make audit`")

    paths = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    for path in paths:
        rel = path.relative_to(ROOT)
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        events = triggers(doc)
        if not events:
            errors.append(f"{rel}: no `on:` triggers found")
        for event, filters in events.items():
            if event not in ALLOWED_EVENTS:
                errors.append(f"{rel}: the trigger `{event}` is not allowed")
            elif event == "push" and filters != ALLOWED_PUSH:
                errors.append(f"{rel}: `push` must be limited to `tags: ['v*']`")

    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    if errors:
        return 1
    print(f"workflow triggers: {len(paths)} workflow(s) run only for a tag or by hand")
    return 0


if __name__ == "__main__":
    sys.exit(main())
