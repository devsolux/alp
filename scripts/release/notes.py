"""The text of a GitHub release.

    notes.py VERSION MACOS WINDOWS > notes.md

MACOS is ``notarized``, ``developer-id`` or ``ad-hoc``, WINDOWS is ``azure`` or ``none``:
the signing plan of ``prepare.py``. The build jobs fail when a finished file does not match
that plan, so the text is true for every release that gets published. A version without a
section in the changelog can only be a dry run and takes the unreleased changes.
"""

from __future__ import annotations

import os
import sys

from files import APP_NAME, CHECKSUMS
from prepare import changelog_section

MACOS = {
    "notarized": "signed with our Apple Developer ID and notarized by Apple",
    "developer-id": "signed with our Apple Developer ID, not notarized by Apple",
    "ad-hoc": "an ad-hoc signature without a name, because this release has no Apple "
    "certificate. The Sigstore bundle proves the origin",
}
WINDOWS = {
    "azure": "Authenticode signature with a timestamp, through Azure Artifact Signing",
    "none": "no Authenticode signature. The Sigstore bundle proves the origin",
}


def notes(version: str, macos: str, windows: str, repository: str) -> str:
    changes = changelog_section(version) or changelog_section("Unreleased") or ""
    prefix = f"{APP_NAME}-{version}"
    workflow = f"https://github.com/{repository}/.github/workflows/release.yml"
    parts = [
        f"## Changes\n\n{changes}",
        f"""## Which file

| System | File |
|---|---|
| macOS, Apple Silicon | `{prefix}-macos-aarch64.dmg` |
| macOS, Intel | `{prefix}-macos-x86_64.dmg` |
| Windows, x64 | `{prefix}-windows-x64.exe` |
| Windows, Arm | `{prefix}-windows-arm64.exe` |
| Linux, x86_64 | `{prefix}-linux-x86_64.AppImage` |
| Linux, aarch64 | `{prefix}-linux-aarch64.AppImage` |

The `.app.tar.gz` files are for SoluxHub. The Linux files need glibc 2.39 or newer.""",
        """## Install and update

Download the file for your system and install it. To update, install the new version over the old
one. ALP itself does not look for updates. Your settings and data stay where they are.

SoluxHub also installs and updates ALP on macOS, Linux and Windows. It is not available to
everyone yet.

On Windows, uninstall ALP first if you installed it with an `.msi` file or for all users. This
installer needs no administrator rights, so it cannot remove that copy.""",
        f"""## Signatures

- **macOS:** {MACOS[macos]}.
- **Windows:** {WINDOWS[windows]}.
- **Linux:** the Sigstore bundle proves the origin.
- **Every file** has a Sigstore bundle, `<file>.sigstore.json`, and is listed in `{CHECKSUMS}`.

Check a file with [cosign](https://docs.sigstore.dev/cosign/system_config/installation/):

```bash
cosign verify-blob {prefix}-linux-x86_64.AppImage \\
  --bundle {prefix}-linux-x86_64.AppImage.sigstore.json \\
  --certificate-identity {workflow}@refs/tags/v{version} \\
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```""",
    ]
    first = []
    if macos != "notarized":
        first.append(
            "- **macOS** says that Apple could not check the app. Check the file as described "
            "above, open the app once, then choose **Open Anyway** in System Settings > "
            "Privacy & Security."
        )
    if windows != "azure":
        first.append(
            "- **Windows** may say that it protected your PC. Check the file as described "
            "above, then choose **More info** and **Run anyway**."
        )
    if first:
        parts.append(
            "## Open a downloaded copy for the first time\n\n" + "\n".join(first)
        )
    return "\n\n".join(parts) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in MACOS or argv[2] not in WINDOWS:
        print(__doc__, file=sys.stderr)
        return 2
    repository = os.environ.get("GITHUB_REPOSITORY", "devsolux/alp")
    sys.stdout.write(notes(*argv, repository))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
