"""Report outdated dependencies and GitHub actions, for `make audit`.

An outdated version alone is only reported. The command fails when a used version of an
action has a known advisory, when the pinned commit is not the one its version names,
and when GitHub does not offer the pinned Python for a runner of the release. The other
parts of `make audit` check the lockfiles against advisories.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CARGO = ("rust", "frontend/src-tauri", "examples/cross_device_travel")
USES = re.compile(r"uses:\s*([\w.-]+/[\w.-]+)(?:/[\w./-]+)?@(\S+)(?:\s+#\s*(\S+))?")
PYTHON = re.compile(r"PYTHON_VERSION: '(\S+)'")
RUNNER = re.compile(r"(?:runner|runs-on): ((?:ubuntu|macos|windows)-\S+)")
PYTHONS = "https://raw.githubusercontent.com/actions/python-versions/main/versions-manifest.json"
STABLE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def _run(*command: str, folder: str = ".", codes: tuple[int, ...] = (0,)):
    result = subprocess.run(
        command, cwd=ROOT / folder, capture_output=True, text=True, check=False
    )
    if result.returncode not in codes:
        sys.exit(f"error: {' '.join(command)} in {folder} failed:\n{result.stderr}")
    return result


def python() -> list[str]:
    lines = _run("uv", "tree", "--frozen", "--outdated", "--depth", "1")
    found = [
        re.sub(r" \(extra: [^)]*\)", "", line[4:]) for line in lines.stdout.splitlines()
    ]
    return sorted({line for line in found if "(latest: " in line})


def rust(folder: str) -> list[str]:
    output = _run("cargo", "update", "--dry-run", "--verbose", folder=folder).stderr
    changes = re.findall(
        r"^ +(?:Updating|Unchanged) (\S+ v\S+ (?:->|\().*)$", output, re.MULTILINE
    )
    return sorted(changes)


def npm() -> list[str]:
    # npm ends with 1 when something is outdated, and also when it failed.
    result = _run("npm", "outdated", "--json", folder="frontend", codes=(0, 1))
    found = json.loads(result.stdout or "{}")
    if "error" in found:
        sys.exit(f"error: npm outdated failed:\n{found['error'].get('summary')}")
    # npm names the current version only for installed packages, the lockfile always.
    lock = json.loads((ROOT / "frontend/package-lock.json").read_text(encoding="utf-8"))
    return [
        f"{name} {lock['packages'][f'node_modules/{name}']['version']} "
        f"(latest: {entry['latest']})"
        for name, entry in sorted(found.items())
    ]


def _tags(repository: str) -> dict[str, str]:
    """Each tag of a GitHub repository with the commit it names."""
    listed = _run("git", "ls-remote", "--tags", f"https://github.com/{repository}")
    tags = {}
    # An annotated tag is listed twice; the second line, with ^{}, has the commit.
    for line in listed.stdout.splitlines():
        commit, ref = line.split("\t")
        tags[ref.removeprefix("refs/tags/").removesuffix("^{}")] = commit
    return tags


def _advisories(repository: str, version: str) -> list[str]:
    affects = urllib.parse.quote(f"{repository}@{version.removeprefix('v')}")
    url = f"https://api.github.com/advisories?ecosystem=actions&affects={affects}"
    with urllib.request.urlopen(url, timeout=30) as response:
        return [f"{a['ghsa_id']} {a['summary']}" for a in json.load(response)]


def action(repository: str, commit: str, version: str) -> tuple[list[str], list[str]]:
    """What is outdated about one used action, and what is wrong with it."""
    tags = _tags(repository)
    if tags.get(version) != commit:
        return [], [f"{repository}: {version or 'no version'} is not {commit}"]
    stable = {m.groups(): tag for tag in tags if (m := STABLE.fullmatch(tag))}
    latest = stable[max(stable, key=lambda parts: [int(part) for part in parts])]
    wrong = [f"{repository} {version}: {a}" for a in _advisories(repository, version)]
    newer = f"{repository} {version} (latest: {latest})"
    return ([newer] if latest != version else []), wrong


def _pythons() -> list[dict]:
    with urllib.request.urlopen(PYTHONS, timeout=30) as response:
        return json.load(response)


def missing_python(workflow: str) -> list[str]:
    """The runners of a workflow that cannot install the Python it pins.

    The last versions of a Python line come as source only, and GitHub then has them for
    Linux but not for macOS and Windows.
    """
    version = PYTHON.search(workflow)[1]
    builds = [
        build
        for python in _pythons()
        if python["version"] == version
        for build in python["files"]
    ]
    wrong = []
    for runner in sorted(set(RUNNER.findall(workflow))):
        system, release = runner.split("-")[:2]
        platform = {"ubuntu": "linux", "macos": "darwin", "windows": "win32"}[system]
        arm = runner.endswith("-arm") or (
            system == "macos" and not runner.endswith("-intel")
        )
        if not any(
            build["platform"] == platform
            and build["arch"] == ("arm64" if arm else "x64")
            and build.get("platform_version", release) == release
            for build in builds
        ):
            wrong.append(f"GitHub has no Python {version} for {runner}")
    return wrong


def main() -> int:
    used = set()
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        used.update(USES.findall(path.read_text(encoding="utf-8")))
    # Every call waits for the network, so they all run at once.
    with ThreadPoolExecutor() as pool:
        actions = [pool.submit(action, *entry) for entry in sorted(used)]
        release = ROOT / ".github/workflows/release.yml"
        runners = pool.submit(missing_python, release.read_text(encoding="utf-8"))
        report = {
            "Python (uv.lock)": pool.submit(python),
            **{f"Rust ({f}/Cargo.lock)": pool.submit(rust, f) for f in CARGO},
            "npm (frontend/package-lock.json)": pool.submit(npm),
        }
    results = {title: future.result() for title, future in report.items()}
    checked = [future.result() for future in actions]
    results["GitHub actions"] = [line for outdated, _ in checked for line in outdated]
    for title, lines in results.items():
        print(f"{title}: {len(lines) or 'nothing'} outdated")
        for line in lines:
            print(f"  {line}")
    wrong = [problem for _, problems in checked for problem in problems]
    wrong += runners.result()
    for problem in wrong:
        print(f"error: {problem}", file=sys.stderr)
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
