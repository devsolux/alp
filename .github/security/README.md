# Dependency and code security checks

All checks run locally; GitHub Actions only publishes releases. They run once
before a release, as part of `make release-check`. To run one by name, from the
repository root:

| Command | What it checks |
| --- | --- |
| `make security` | `gitleaks` over the whole history, `trivy fs` (HIGH and CRITICAL vulnerabilities and misconfiguration, also without a fix), `make trivy-image`, `make workflows`, Bandit (high severity, high confidence), Semgrep (`p/python`, `p/security-audit`) |
| `make audit` | OSV advisories for every package in `uv.lock`, `cargo-deny` advisories and sources for `rust/Cargo.lock` and `frontend/src-tauri/Cargo.lock`, `npm audit` through `frontend/scripts/check-audit.mjs`, and `make outdated` |
| `make workflows` | release-only workflow triggers, `actionlint`, `zizmor` |
| `make trivy-image` | `trivy image` on the CPU image, HIGH and CRITICAL findings that have a fix. No image is published |
| `make outdated` | fails for a pinned action with a known advisory or a SHA that is not its version; reports outdated dependencies and actions |

The pre-commit hook scans the staged changes for secrets, and changed workflows
with `actionlint` and `zizmor --offline`. There is no pre-push hook.
`make launchd-install` schedules `make audit clone-stats` weekly through
launchd, only if you run it; logs go to `~/Library/Logs/alp-ci/`. Reports are
written to `.ci-reports/`.

The Python check queries OSV for every PyPI package/version in `uv.lock`,
including optional extras and platform-specific resolutions. No packages are
installed for this audit. Network errors, incomplete responses, unrecognized
package sources, and partial advisory pages fail the check.

Cargo Deny checks both Rust dependency graphs with the lockfiles unchanged. It
rejects vulnerabilities, unsoundness, yanked releases, and unknown registry/Git
sources. Existing upstream maintenance-only notices are listed as exact,
expiring exceptions too; a new maintenance advisory is not automatically
allowed. The reviewed cargo-deny version is 0.22.3; `make audit` warns when
the local version differs.

Semgrep runs in a container image pinned by version and digest. It rejects
every finding in committed, uncommitted and untracked files. In a git checkout
it scans a throwaway repository that holds what `git add -A` would commit, and
it never gets the checkout itself. `SEMGREP_BASELINE=<commit> make semgrep`
reports only what is new since that commit. Mark a false alarm in the line above
it: `# nosemgrep: <rule> -- <reason>`. Scanner and configuration failures are blocking.

`advisory-exceptions.json` is a reviewed policy, not an automatically generated
baseline. Every exception identifies a lockfile, package, exact version, exact
advisory IDs, an upstream reference, a substantive reason, and a UTC expiry date
within 90 days. Expired, stale, duplicate, wildcard, and malformed exceptions
fail the audit. A new advisory on an excepted package is still rejected. Remove
an exception when its package is patched; do not renew it without reviewing the
remaining risk. `make trivy` derives its ignore list from the same file, scoped
to the same package versions and expiry dates. Trivy names a finding by its CVE
when it has one, while OSV answers with GHSA and PYSEC IDs, so an exception that
Trivy also reports lists the CVE in the optional `cves` field. The OSV and
cargo-deny audits match `advisories` only.

The exceptions currently cover:

- **Setuptools and Transformers**, held by the vLLM cap that the `inference-vllm`
  comment in `pyproject.toml` explains. ALP uses neither the source-distribution
  builder and legacy wheel installer nor `transformers serve`.
- **orjson and Pillow**, which have no fixed release yet. orjson comes only with
  the optional `inference-vllm` and `openhands` extras, and its waiver is invalid
  if another package starts using it. ALP does not use Pillow's `ImageMath`.
- **`zvariant`, `zbus_names` and `zvariant_derive`**, maintenance-only notices:
  the crates moved into zbus 6, and Tauri's plugins and keyring still use zbus 5.

None is a blanket exception for future advisories.

## Merge enforcement

Pull requests have no hosted status checks, so GitHub cannot require them.
Merge discipline relies on the commit hook and on reviewers asking which tests
of the changed part ran. Do not add a ruleset that requires a
GitHub Actions status check: no workflow produces one, so it would block
every merge.
