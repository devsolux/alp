# Dependency and code security checks

All checks run locally; GitHub Actions only publishes releases. Run them from
the repository root:

| Command | What it checks |
| --- | --- |
| `make security` | `gitleaks` secrets, `trivy fs` (HIGH/CRITICAL fixable vulnerabilities and secrets), Bandit (high severity, high confidence), Semgrep (`p/python`, `p/security-audit`) |
| `make audit` | OSV advisories for every package in `uv.lock`, `cargo-deny` advisories and sources for `rust/Cargo.lock` and `frontend/src-tauri/Cargo.lock`, `npm audit` through `frontend/scripts/check-audit.mjs` |
| `make workflows` | release-only workflow triggers, `actionlint`, `zizmor` |
| `make trivy-image` | `trivy image` on the image built by `make docker-validate` |

The pre-push hook runs `make ci` and `make trivy`. `make launchd-install`
schedules `make audit security clone-stats` weekly through launchd; logs go
to `~/Library/Logs/alp-ci/`. Reports are written to `.ci-reports/`.

The Python check queries OSV for every PyPI package/version in `uv.lock`,
including optional extras and platform-specific resolutions. No packages are
installed for this audit. Network errors, incomplete responses, unrecognized
package sources, and partial advisory pages fail the check.

Cargo Deny checks both Rust dependency graphs with the lockfiles unchanged. It
rejects vulnerabilities, unsoundness, yanked releases, and unknown registry/Git
sources. Existing upstream maintenance-only notices are listed as exact,
expiring exceptions too; a new maintenance advisory is not automatically
allowed. The reviewed cargo-deny version is 0.21.0; `make audit` warns when
the local version differs.

Semgrep runs in a container image pinned by version and digest. In a git
checkout it rejects findings that are new relative to `origin/main`;
`SEMGREP_FULL=1 make semgrep` (or a non-git copy) scans everything. Scanner
and configuration failures are blocking.

`advisory-exceptions.json` is a reviewed policy, not an automatically generated
baseline. Every exception identifies a lockfile, package, exact version, exact
advisory IDs, an upstream reference, a substantive reason, and a UTC expiry date
within 90 days. Expired, stale, duplicate, wildcard, and malformed exceptions
fail the audit. A new advisory on an excepted package is still rejected. Remove
an exception when its package is patched; do not renew it without reviewing the
remaining risk. `make trivy` derives its ignore list from the same file, scoped
to the same package versions and expiry dates.

The runtime-related exceptions currently cover the Linux GTK3 GLib iterator
issue, Setuptools build/legacy-installer paths constrained by upstream GPU
packaging, and DiskCache. The ALP DSPy optimizer disables disk caching
before use; its waiver is invalid if another package starts using DiskCache or
the validated DSPy version changes. Five other entries are upstream
maintenance-only notices. None is a blanket exception for future advisories.

## Merge enforcement

Pull requests have no hosted status checks, so GitHub cannot require them.
Merge discipline relies on the local hooks and on reviewers asking for
`make ci` and `make security` output. Do not add a ruleset that requires a
GitHub Actions status check: no workflow produces one, so it would block
every merge.
