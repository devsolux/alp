"""What the release workflow decides before it builds anything.

    prepare.py release           may this tag be released, and as which version?
    prepare.py signing           how is each platform signed?
    prepare.py local VERSION     may this version be tagged? (scripts/release/gate.sh)

In the workflow, GitHub's variables say what started the run. A pushed tag has to pass
every check. A manual start is a dry run that publishes nothing: only files that
disagree about the version stop it, and everything else is a notice. Of the secrets this
program sees "true" or "false", never a value.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

import releases
import version as versions

TAG = re.compile(rf"v({versions.RELEASE.pattern})")
CHANGELOG = versions.ROOT / "CHANGELOG.md"

APPLE_ID = ("APPLE_ID", "APPLE_PASSWORD", "APPLE_TEAM_ID")
APPLE_API = ("APPLE_API_KEY", "APPLE_API_ISSUER", "APPLE_API_PRIVATE_KEY")
APPLE_CERTIFICATE = ("APPLE_CERTIFICATE", "APPLE_CERTIFICATE_PASSWORD")
AZURE = (
    "AZURE_TENANT_ID",
    "AZURE_CLIENT_ID",
    "AZURE_CLIENT_SECRET",
    "AZURE_SIGNING_ENDPOINT",
    "AZURE_SIGNING_ACCOUNT",
    "AZURE_SIGNING_PROFILE",
)


def changelog_section(version: str) -> str | None:
    """The text below ``## [version]`` in the changelog, or None if there is none."""
    match = re.search(
        rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|^\[[^\]]+\]: |\Z)",
        CHANGELOG.read_text(encoding="utf-8"),
        re.MULTILINE | re.DOTALL,
    )
    return match[1].strip() or None if match else None


def _output(**values: str) -> None:
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        handle.writelines(f"{name}={value}\n" for name, value in values.items())


def _summary(text: str) -> None:
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
        handle.write(text + "\n")


def _on_branch(commit: str, branch: str) -> bool:
    command = ["git", "merge-base", "--is-ancestor"]
    return (
        subprocess.run(
            [*command, commit, f"refs/remotes/origin/{branch}"],
            cwd=versions.ROOT,
            check=False,
            capture_output=True,
        ).returncode
        == 0
    )


def release_problems(version: str) -> list[str]:
    """Why this run must not release ``version``."""
    found = []
    if os.environ["GITHUB_REF"].startswith("refs/tags/"):
        name = os.environ["GITHUB_REF_NAME"]
        tag = TAG.fullmatch(name)
        if not tag:
            found.append(f"the tag {name} is not v followed by MAJOR.MINOR.PATCH")
        elif tag[1] != version:
            found.append(f"the tag {name} does not match the version {version}")
    else:
        found.append("this run has no tag")
    branch = os.environ["DEFAULT_BRANCH"]
    if not _on_branch(os.environ["GITHUB_SHA"], branch):
        found.append(f"the commit is not on the branch {branch}")
    try:
        published = releases.stable_releases(os.environ["GITHUB_REPOSITORY"])
    except releases.ReleaseError as error:
        found.append(str(error))
    else:
        if published and releases.parse(version) <= published[0][0]:
            found.append(
                f"the version {version} is not higher than the published release "
                f"{published[0][1]}"
            )
    if changelog_section(version) is None:
        found.append(f"CHANGELOG.md has no section for {version}")
    return found


def local(version: str) -> int:
    """What a Mac can tell without GitHub: the tags it knows, and the changelog."""
    listed = subprocess.run(
        ["git", "tag", "--list"],
        cwd=versions.ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    taken = [
        (releases.parse(".".join(tag.groups())), name)
        for name in listed.stdout.split()
        if (tag := releases.TAG.search(name))
    ]
    found = []
    if taken and releases.parse(version) <= max(taken)[0]:
        found.append(
            f"the version {version} is not higher than the tag {max(taken)[1]}; "
            "use make set-version"
        )
    if changelog_section(version) is None:
        found.append(f"CHANGELOG.md has no section for {version}")
    for problem in found:
        print(f"error: {problem}", file=sys.stderr)
    return 1 if found else 0


def release() -> int:
    try:
        version = versions.common_version()
    except (OSError, KeyError, ValueError) as error:
        print(f"::error::{str(error).replace(chr(10), '%0A')}")
        return 1
    tagged = os.environ["GITHUB_EVENT_NAME"] == "push"
    found = release_problems(version)
    for problem in found:
        print(f"::{'error' if tagged else 'notice'}::{problem}")
    if tagged and found:
        return 1
    rust = (versions.ROOT / "rust-toolchain.toml").read_text(encoding="utf-8")
    _output(version=version, rust=re.search(r'^channel = "(.+)"$', rust, re.M)[1])
    _summary(f"### ALP {version} ({'release' if tagged else 'dry run'})\n")
    return 0


def _present(names: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """The names that are set, and those that are missing."""
    there = [name for name in names if os.environ[f"HAS_{name}"] == "true"]
    return there, [name for name in names if name not in there]


def signing() -> int:
    half = False
    for group in (APPLE_ID, APPLE_API, APPLE_CERTIFICATE):
        there, missing = _present(group)
        if there and missing:
            half = True
            print(
                f"::error::Only a part of {', '.join(group)} is set; missing: "
                f"{', '.join(missing)}. Set all of them or none."
            )
    if half:
        return 1

    certificate = bool(_present(APPLE_CERTIFICATE)[0])
    login = "apple-id" if _present(APPLE_ID)[0] else ""
    login = login or ("api-key" if _present(APPLE_API)[0] else "")
    if certificate and login:
        macos, notary = "notarized", login
    elif certificate:
        macos, notary = "developer-id", ""
        print(
            "::warning::No Apple ID and no API key is set: the Mac app gets the "
            "Developer ID, but Apple does not notarize it"
        )
    else:
        macos, notary = "ad-hoc", ""
        print(
            "::warning::APPLE_CERTIFICATE is not set: the Mac app gets an ad-hoc "
            "signature, and the Sigstore bundle is the only proof of its origin"
        )
        if login:
            print(
                "::warning::The Apple login goes unused: Apple notarizes only apps "
                "signed with a Developer ID certificate"
            )

    missing = _present(AZURE)[1]
    windows = "none" if missing else "azure"
    if missing:
        print(
            "::notice::The Windows files get no Authenticode signature, and the "
            "Sigstore bundle is the only proof of their origin. Not set: "
            f"{', '.join(missing)}"
        )

    _output(macos=macos, notary=notary, windows=windows)
    _summary(
        "### Signatures\n\n| Files | Signature |\n|---|---|\n"
        f"| macOS | {macos}{f' ({notary})' if notary else ''} |\n"
        f"| Windows | {windows} |\n| Linux | Sigstore |\n"
        "| Every file | Sigstore |\n"
    )
    return 0


def main(argv: list[str]) -> int:
    match argv:
        case ["release"]:
            return release()
        case ["signing"]:
            return signing()
        case ["local", version]:
            return local(version)
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
