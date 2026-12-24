# ALP · the local pipeline and the git and GitHub helpers. Day-to-day commands (setup, run,
# test one thing) are in ./dev.sh; AGENTS.md lists both.
#
# GitHub Actions only builds, signs and publishes releases. Every other check runs here:
#
#   make ci             format, lint, type checks, all tests, a build, the container images
#   make security       secrets, vulnerabilities, misconfiguration, workflows, SAST
#   make audit          known advisories in the lockfiles; outdated versions are only reported
#   make release-check  all three, once, before a release
#
# Nothing here runs for a commit or a push. The pre-commit hook (.pre-commit-config.yaml)
# formats and lints the changed files and looks for secrets; there is no pre-push hook.
#
#   make github-bootstrap                               new machine or new repository
#   make github-push GITHUB_COMMIT_MSG='feat: <what>'   commit and push main
#   make set-version VERSION=1.2.3                      write a new version into every file
#   make release-check, then make release-tag           docs/development/release.md
#
# `main` is the only branch, here and on GitHub. These targets never force push, never rewrite
# history and never skip a hook. Written for the GNU Make 3.81 that ships with macOS (no
# .ONESHELL, no .SHELLFLAGS).

SHELL := /bin/bash
.DEFAULT_GOAL := help
# Make 3.81 has no .SHELLFLAGS: recipes of more than one command start with this instead.
STRICT := set -euo pipefail

ROOT        := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
REPORTS     := $(ROOT)/.ci-reports
export UV_PYTHON ?= 3.13
# English tool messages, as on the GitHub runners (some tests assert on git's).
export LANGUAGE := en

# Prefer rustup's cargo proxies so the root rust-toolchain.toml pin (1.100.1) is honored,
# as it was on the GitHub runners. Homebrew's standalone cargo ignores it.
RUSTUP_PROXIES := $(patsubst %/cargo,%,$(firstword $(wildcard /opt/homebrew/opt/rustup/bin/cargo $(HOME)/.cargo/bin/cargo)))
ifneq ($(RUSTUP_PROXIES),)
export PATH := $(RUSTUP_PROXIES):$(PATH)
endif

PY_EXTRAS   := --extra dev --extra framework-comparison --extra server --extra inference-cloud
TEST_MARKS  := not live and not cloud and not hub
COV_MIN     := 60
# Interpreter for stdlib-only maintenance scripts (never the project venv).
PY_TOOL     := uv run --no-project --python 3.13 python

# Stops and names every missing tool; a check is never skipped. docs/development/workflow.md
# says how to install them.
define need
@missing=""; for tool in $(1); do command -v "$$tool" >/dev/null 2>&1 || missing="$$missing $$tool"; done; \
if [ -n "$$missing" ]; then echo "error: missing tools:$$missing (docs/development/workflow.md)"; exit 1; fi
endef
define need-docker
$(call need,docker)
@docker info >/dev/null 2>&1 || { echo "error: Docker is not running"; exit 1; }
endef

BANDIT_VERSION     := 1.9.4
CARGO_DENY_VERSION := 0.22.3
NPM_VERSION        := 11.21.3
TRIVY_SKIP_DIRS    := .venv,.venv-py314,.pytest_cache,frontend/node_modules,rust/target,frontend/src-tauri/target,examples/cross_device_travel/target,site,.ci-reports,.claude/worktrees

IMAGE    ?= alp-validation:cpu
PLATFORM ?=

# ── GitHub ───────────────────────────────────────────────────────────────────────────────────
GITHUB_ORG  ?= devsolux
GITHUB_REPO ?= alp
GITHUB_FULL ?= $(GITHUB_ORG)/$(GITHUB_REPO)
# Public: GitHub Pages (the docs and install.sh) and the release downloads are only reachable in a
# public repository.
GITHUB_VISIBILITY ?= public
# Used by github-remote-ssh, when origin is added by hand instead of by `gh repo create`.
GIT_REMOTE_SSH ?= git@github.com:$(GITHUB_FULL).git

# Commit subject for github-push, in Conventional Commits form (CONTRIBUTING.md):
# `<type>(<optional scope>): <what changed>`, at most 72 characters.
GITHUB_COMMIT_MSG ?=
export GITHUB_COMMIT_MSG
COMMIT_TYPES   := feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert
COMMIT_PATTERN := ^($(COMMIT_TYPES))(\([a-z0-9._/-]+\))?!?: [^ ]

# Run after `git add -A`: unstages everything and stops when a file that holds secrets was
# staged. .gitignore already keeps them out; this catches a forced add or a new name.
GUARD_STAGED_SECRETS = \
	SECRETS=$$(git diff --cached --name-only -- '.env' '.env.*' '**/.env' '**/.env.*' '*.pem' '*.p12' '*.p8' '*.key' '*.keystore' '*.jks' ':!:.env.example' ':!:**/.env.example'); \
	if [ -n "$$SECRETS" ]; then \
		git reset --quiet; \
		echo "error: refusing to commit files that hold secrets:"; echo "$$SECRETS" | sed 's/^/  /'; \
		exit 1; \
	fi

.PHONY: help setup build format hooks \
        ci ci-containers lint versions test test-py314 rust desktop-check frontend docs docs-wiki \
        bash-test installer-matrix images desktop-linux \
        security secrets trivy trivy-image workflows bandit semgrep \
        audit audit-python audit-rust audit-npm outdated \
        set-version release-check release-test release-tag act \
        clone-stats launchd-install launchd-uninstall clean-reports \
        git-check github-check github-auth git-init git-main require-repo require-main \
        require-origin github-initial-commit github-repo-create github-remote-ssh \
        github-public github-verify github-pull github-push github-bootstrap

help: ## List targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | \
	  awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-24s\033[0m %s\n", $$1, $$2}'

$(REPORTS):
	@mkdir -p $(REPORTS)

# ---------------------------------------------------------------- setup ----

setup: ## Install Python deps (3.13 venv) and the git hooks
	uv sync $(PY_EXTRAS)
	@$(MAKE) --no-print-directory hooks

build: ## Build the alp_rust PyO3 extension into the venv
	uv run maturin develop --manifest-path rust/crates/alp-python/Cargo.toml

format: ## Auto-format the Python and Rust sources
	uv run --extra dev ruff format src/ tests/ scripts/
	@$(STRICT); for manifest in $(CARGO_MANIFESTS); do cargo fmt --manifest-path "$$manifest" --all; done

hooks: ## Install the pre-commit git hook (pre-commit from the dev extra)
	@if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then \
	  uv run --extra dev pre-commit install --install-hooks; \
	else \
	  echo "hooks: not a git checkout; skipping (make github-bootstrap installs them)"; \
	fi

# ------------------------------------------------------------------- ci ----

# Two lanes at the same time: what runs on this Mac, and what runs in containers. The second
# one writes to a log, which is shown when it fails.
CI_HOST       := lint test test-py314 rust desktop-check frontend docs
CI_CONTAINERS := bash-test desktop-linux installer-matrix images
CI_LOG        := $(REPORTS)/ci-containers.log
ci: $(REPORTS) ## Everything: format, lint, type checks, all tests, a build, the container images
	$(call need,uv cargo rustup node npm shellcheck git)
	$(need-docker)
	@$(STRICT); start=$$SECONDS; \
	echo "make ci: $(CI_CONTAINERS) run in the background, see $(CI_LOG)"; \
	$(MAKE) --no-print-directory ci-containers > $(CI_LOG) 2>&1 & containers=$$!; \
	host=0; $(MAKE) --no-print-directory $(CI_HOST) || host=$$?; \
	echo "make ci: waiting for the containers"; \
	if ! wait $$containers; then tail -60 $(CI_LOG); echo "error: a container check failed: $(CI_LOG)"; exit 1; fi; \
	[ $$host -eq 0 ] || exit $$host; \
	echo "make ci: all checks passed in $$(( (SECONDS - start) / 60 )) minutes"

ci-containers: $(CI_CONTAINERS)

CARGO_MANIFESTS := rust/Cargo.toml frontend/src-tauri/Cargo.toml examples/cross_device_travel/Cargo.toml
lint: versions ## Format and lint: Python, Rust, shell scripts; every file names the same version
	$(call need,uv cargo shellcheck git)
	uv run --extra dev ruff check src/ tests/ scripts/
	uv run --extra dev ruff format --check src/ tests/ scripts/
	@$(STRICT); for manifest in $(CARGO_MANIFESTS); do cargo fmt --manifest-path "$$manifest" --all --check; done
	@$(STRICT); scripts/ci/shell-files.sh | xargs -0 shellcheck -x -S warning; echo "shellcheck: OK"

versions: ## Every file that repeats the version names the same one, lockfiles included
	@$(PY_TOOL) scripts/release/version.py check

test: $(REPORTS) ## Python test suite with coverage gate (Python 3.13)
	uv sync $(PY_EXTRAS)
	uv run maturin develop --manifest-path rust/crates/alp-python/Cargo.toml
	COVERAGE_CORE=sysmon uv run pytest tests/ -n auto -q --tb=short -m "$(TEST_MARKS)" \
	  --cov=alp --cov-report=term-missing --cov-report=xml:$(REPORTS)/coverage.xml \
	  --cov-fail-under=$(COV_MIN)

test-py314: ## Python test suite on 3.14 (newest supported) in .venv-py314
	UV_PROJECT_ENVIRONMENT=.venv-py314 UV_PYTHON=3.14 uv sync $(PY_EXTRAS)
	UV_PROJECT_ENVIRONMENT=.venv-py314 UV_PYTHON=3.14 \
	  uv run maturin develop --manifest-path rust/crates/alp-python/Cargo.toml
	UV_PROJECT_ENVIRONMENT=.venv-py314 UV_PYTHON=3.14 COVERAGE_CORE=sysmon \
	  uv run pytest tests/ -n auto -q --tb=short -m "$(TEST_MARKS)"

rust: ## Clippy (-D warnings) and tests for the Rust workspace and example
	cd rust && cargo clippy --workspace --all-targets -- -D warnings
	cd rust && cargo test --workspace
	cargo clippy --locked --manifest-path examples/cross_device_travel/Cargo.toml --all-targets -- -D warnings
	cargo test --locked --manifest-path examples/cross_device_travel/Cargo.toml

# Tauri checks at compile time that the web UI exists. The page itself does not matter here.
desktop-check: ## Tauri desktop crate on this Mac: clippy (-D warnings) and tests
	@mkdir -p frontend/dist; [ -f frontend/dist/index.html ] || echo '<html><body></body></html>' > frontend/dist/index.html
	cd frontend/src-tauri && cargo clippy --locked --all-targets -- -D warnings
	cd frontend/src-tauri && cargo test --locked

frontend: ## Frontend install, tests, type-check and build
	@v=$$(npm --version); [ "$$v" = "$(NPM_VERSION)" ] || \
	  echo "warning: npm $$v differs from the reviewed npm $(NPM_VERSION) (frontend/package.json packageManager)"
	cd frontend && npm ci
	cd frontend && node --test scripts/check-audit.node-test.mjs
	cd frontend && npm test
	cd frontend && npx tsc --noEmit
	cd frontend && npm run build

docs: ## Build the MkDocs site; any warning fails it, as in the Pages deploy
	uv run --extra docs mkdocs build --strict

docs-wiki: ## Export GitHub Wiki pages to dist/alp-wiki.zip
	$(PY_TOOL) scripts/export_wiki.py dist/alp-wiki.zip

bash-test: ## Installer bats tests (in Docker by default; BATS_MODE=local to use host bats)
	PLATFORM=$(PLATFORM) scripts/ci/bats.sh

desktop-linux: ## Tauri desktop crate on Linux, in a container: clippy (-D warnings) and tests
	scripts/ci/desktop-linux.sh

installer-matrix: ## Run install.sh end-to-end in Ubuntu 22.04/24.04 and Fedora 40 containers
	PLATFORM=$(PLATFORM) scripts/ci/installer-matrix.sh

# The images are built where people run them, not published. ROCm exists only for x86_64, so
# that one is emulated.
images: ## Build every container image natively and start each one once
	IMAGE=$(IMAGE) PLATFORM=$(PLATFORM) scripts/ci/docker-validate.sh deploy/docker/Dockerfile cpu
	IMAGE=alp-validation:sandbox PLATFORM=$(PLATFORM) scripts/ci/docker-validate.sh deploy/docker/Dockerfile.sandbox sandbox
	IMAGE=alp-validation:nvidia PLATFORM=$(PLATFORM) scripts/ci/docker-validate.sh deploy/docker/Dockerfile.gpu gpu
	IMAGE=alp-validation:rocm PLATFORM=linux/amd64 scripts/ci/docker-validate.sh deploy/docker/Dockerfile.gpu.rocm gpu

# ------------------------------------------------------------- security ----

security: secrets trivy workflows bandit semgrep trivy-image ## Secrets, vulnerabilities, misconfiguration, workflows, SAST
	@echo "make security: all checks passed"

secrets: ## gitleaks over the whole git history (the working tree outside git)
	$(call need,gitleaks)
	scripts/ci/gitleaks.sh

# An accepted finding is in .github/security/advisory-exceptions.json, with its reason and the
# day it ends.
trivy: $(REPORTS) ## trivy: HIGH and CRITICAL vulnerabilities and misconfiguration in the source tree
	$(call need,trivy uv)
	$(PY_TOOL) scripts/ci/trivy-ignore.py > $(REPORTS)/trivyignore.yaml
	trivy fs --quiet --scanners vuln,misconfig --severity HIGH,CRITICAL \
	  --ignorefile $(REPORTS)/trivyignore.yaml --skip-dirs $(TRIVY_SKIP_DIRS) --exit-code 1 .

# No image is published, so this one stands for what people build from the Dockerfile. Only a
# finding that a newer base image or package fixes can be acted on here.
trivy-image: $(REPORTS) ## trivy: fixable HIGH and CRITICAL vulnerabilities in IMAGE (default: the CPU image)
	$(call need,trivy uv)
	$(need-docker)
	@docker image inspect $(IMAGE) >/dev/null 2>&1 || \
	  IMAGE=$(IMAGE) PLATFORM=$(PLATFORM) scripts/ci/docker-validate.sh deploy/docker/Dockerfile cpu
	$(PY_TOOL) scripts/ci/trivy-ignore.py > $(REPORTS)/trivyignore.yaml
	trivy image --quiet --severity HIGH,CRITICAL --ignore-unfixed \
	  --ignorefile $(REPORTS)/trivyignore.yaml --exit-code 1 $(IMAGE)

workflows: ## Release-only trigger policy, actionlint, zizmor
	$(call need,uv actionlint shellcheck zizmor)
	uv run --extra dev python scripts/ci/check-workflow-triggers.py
	actionlint
	zizmor --no-progress .github/workflows

bandit: ## Bandit: reject HIGH severity + HIGH confidence findings
	$(call need,uvx)
	uvx --python 3.13 bandit==$(BANDIT_VERSION) -r src/alp -lll -iii -f screen

semgrep: $(REPORTS) ## Semgrep (pinned image) over the Python source, uncommitted work included
	$(need-docker)
	scripts/ci/semgrep.sh $(REPORTS)/semgrep.json

# ---------------------------------------------------------------- audit ----

audit: audit-python audit-rust audit-npm outdated ## Known advisories in the lockfiles and actions fail; outdated versions are reported
	@echo "make audit: all checks passed"

audit-python: $(REPORTS) ## OSV advisories for every package in uv.lock
	$(call need,uv)
	$(PY_TOOL) scripts/security/audit_dependencies.py python \
	  --lockfile uv.lock --output $(REPORTS)/python-lock-audit.json

audit-rust: $(REPORTS) ## cargo-deny advisories + sources for both Cargo.lock files
	$(call need,uv cargo cargo-deny)
	@v=$$(cargo deny --version 2>/dev/null | awk '{print $$2}'); [ "$$v" = "$(CARGO_DENY_VERSION)" ] || \
	  echo "warning: cargo-deny $${v:-missing} differs from the reviewed $(CARGO_DENY_VERSION) (cargo install cargo-deny --version $(CARGO_DENY_VERSION) --locked)"
	@set -euo pipefail; \
	for pair in rust:backend frontend/src-tauri:desktop; do \
	  dir=$${pair%%:*}; name=$${pair##*:}; \
	  echo "cargo-deny: $$dir"; \
	  $(PY_TOOL) scripts/security/audit_dependencies.py cargo-config \
	    --lockfile $$dir/Cargo.lock --output $(REPORTS)/deny-$$name.toml; \
	  cargo deny --manifest-path $$dir/Cargo.toml --config $(REPORTS)/deny-$$name.toml \
	    --locked --format json check --audit-compatible-output advisories sources \
	    > $(REPORTS)/rust-advisories-$$name.json 2> $(REPORTS)/rust-advisories-$$name.diag.jsonl || \
	    { echo "cargo-deny rejected $$dir; see $(REPORTS)/rust-advisories-$$name.*"; exit 1; }; \
	done

audit-npm: $(REPORTS) ## npm audit through the reviewed exception policy
	$(call need,node npm)
	@set -euo pipefail; status=0; \
	(cd frontend && npm audit --json) > $(REPORTS)/npm-audit.json || status=$$?; \
	if [ $$status -gt 1 ]; then echo "npm audit failed to run (exit $$status)"; exit $$status; fi; \
	node frontend/scripts/check-audit.mjs $(REPORTS)/npm-audit.json

outdated: ## Report outdated dependencies and actions; fail for an action with a known advisory or a wrong SHA
	$(call need,uv cargo npm git)
	@$(PY_TOOL) scripts/ci/outdated.py

# -------------------------------------------------------------- release ----
# In this order, on main, and only for a release: docs/development/release.md.

set-version: ## Write VERSION=X.Y.Z into every file that repeats it and refresh the lockfiles
	$(call need,uv cargo npm)
	@[ -n "$(VERSION)" ] || { echo "usage: make set-version VERSION=X.Y.Z"; exit 1; }
	@$(PY_TOOL) scripts/release/version.py set "$(VERSION)"

# One after the other, also with make -j. gate.sh remembers the commit that passed.
release-check: ## Before a release, once: ci, security, audit, version, changelog, release scripts
	@scripts/release/gate.sh begin
	@$(MAKE) --no-print-directory ci
	@$(MAKE) --no-print-directory security
	@$(MAKE) --no-print-directory audit
	@$(MAKE) --no-print-directory release-test
	@scripts/release/gate.sh pass

release-test: ## Tests of the release scripts and the release workflow
	uv run --extra dev pytest tests/release -q -n auto

release-tag: ## Create the tag of the commit that passed release-check; pushes nothing
	@scripts/release/gate.sh tag

# act runs Linux jobs only, without secrets. It never signs, publishes or deploys.
JOB       ?= prepare
ACT_FLAGS ?= --dryrun
ACT_IMAGE ?= catthehacker/ubuntu:act-24.04
act: ## Try a Linux job of the release workflow with act: JOB=prepare|build|collect (ACT_FLAGS= to really run it)
	$(call need,act)
	$(need-docker)
	@case "$(JOB)" in prepare|build|collect) ;; *) echo "error: act runs prepare, build or collect, not '$(JOB)'"; exit 1 ;; esac
	act workflow_dispatch -W .github/workflows/release.yml -j $(JOB) \
	  --matrix target:linux-x86_64 --container-architecture linux/amd64 -P ubuntu-24.04=$(ACT_IMAGE) $(ACT_FLAGS)

# ------------------------------------------------------------ scheduled ----

clone-stats: ## Fetch GitHub clone traffic into .github/clone-stats/ (needs gh auth)
	$(PY_TOOL) scripts/ci/clone-stats.py

LAUNCHD_LABEL := com.devsolux.alp.ci-audit
LAUNCHD_PLIST := $(HOME)/Library/LaunchAgents/$(LAUNCHD_LABEL).plist
launchd-install: ## Schedule a weekly make audit (macOS launchd)
	@mkdir -p $(HOME)/Library/LaunchAgents $(HOME)/Library/Logs/alp-ci
	sed -e 's|__REPO__|$(ROOT)|g' -e 's|__HOME__|$(HOME)|g' \
	  deploy/launchd/$(LAUNCHD_LABEL).plist > $(LAUNCHD_PLIST)
	plutil -lint $(LAUNCHD_PLIST)
	-launchctl bootout gui/$$(id -u) $(LAUNCHD_PLIST) 2>/dev/null
	launchctl bootstrap gui/$$(id -u) $(LAUNCHD_PLIST)
	@echo "Installed $(LAUNCHD_LABEL): Mondays 09:00, logs in ~/Library/Logs/alp-ci/"

launchd-uninstall: ## Remove the scheduled local audit
	-launchctl bootout gui/$$(id -u) $(LAUNCHD_PLIST)
	rm -f $(LAUNCHD_PLIST)

clean-reports: ## Delete local CI reports
	rm -rf $(REPORTS)

# ------------------------------------------------------- git and GitHub ----

git-check:
	@command -v git >/dev/null 2>&1 || { echo "error: git is required"; exit 1; }

github-check: git-check
	@command -v gh >/dev/null 2>&1 || { echo "error: GitHub CLI (gh) is required: https://cli.github.com"; exit 1; }

require-repo: git-check
	@git rev-parse --git-dir >/dev/null 2>&1 || { echo "error: not a git repository (run: make git-init)"; exit 1; }
	@# A lock is either a running git command or what an interrupted one left behind. Only a
	@# person can tell which, so nothing is removed here.
	@if test -f "$$(git rev-parse --git-path index.lock)"; then \
		echo "error: $$(git rev-parse --git-path index.lock) exists. Wait for the other git command, or remove the file if none is running."; \
		exit 1; \
	fi

require-main: require-repo
	@BRANCH=$$(git symbolic-ref --quiet --short HEAD 2>/dev/null || true); \
	if [ "$$BRANCH" != "main" ]; then \
		echo "error: main is the only branch; refusing on '$${BRANCH:-detached HEAD}'"; \
		exit 1; \
	fi

require-origin: require-repo
	@git remote get-url origin >/dev/null 2>&1 || { echo "error: no origin remote (run: make github-repo-create or make github-remote-ssh)"; exit 1; }

github-auth: github-check ## Sign the GitHub CLI in (interactive, once per machine)
	gh auth login

git-init: git-check ## Create the repository with main as its branch, if there is none
	@if git rev-parse --git-dir >/dev/null 2>&1; then \
		echo "Git repository already initialized."; \
	else \
		git init -b main; \
	fi

git-main: require-repo ## Make sure the current branch is main (renames only a repository without commits)
	@BRANCH=$$(git symbolic-ref --quiet --short HEAD 2>/dev/null || true); \
	if [ "$$BRANCH" = "main" ]; then \
		echo "Already on main."; \
	elif ! git rev-parse --verify --quiet HEAD >/dev/null; then \
		git symbolic-ref HEAD refs/heads/main; \
		echo "Branch set to main (no commits yet)."; \
	else \
		echo "error: on '$${BRANCH:-detached HEAD}', and the repository has commits. Bring the work to main with a fast-forward or a merge; a branch is not renamed over main."; \
		exit 1; \
	fi

github-initial-commit: require-main ## First commit, only when there is no history yet (the hooks run)
	@if git rev-parse --verify --quiet HEAD >/dev/null; then \
		echo "Repository already has commits; skipping the initial commit."; \
	else \
		$(STRICT); \
		git add -A; \
		if git diff --cached --quiet; then \
			echo "error: nothing to commit"; exit 1; \
		fi; \
		$(GUARD_STAGED_SECRETS); \
		git commit -m "chore: initial commit"; \
	fi

# Creates the repository and pushes main. A repository that already exists on GitHub is never
# pushed into from here: it may hold another project's history (see github-public).
github-repo-create: github-check require-main ## Create the repository on GitHub (GITHUB_VISIBILITY, default public) and push main
	@case "$(GITHUB_VISIBILITY)" in private|public|internal) ;; \
		*) echo "error: GITHUB_VISIBILITY must be private, public or internal"; exit 1 ;; esac
	@if git remote get-url origin >/dev/null 2>&1; then \
		echo "Remote origin already exists:"; \
		git remote -v; \
		echo "Skipping gh repo create. Run: make github-push"; \
	elif INFO=$$(gh repo view "$(GITHUB_FULL)" --json visibility,defaultBranchRef \
		--jq '(.visibility | ascii_downcase) + ", default branch " + (.defaultBranchRef.name // "none")' 2>/dev/null); then \
		echo "error: $(GITHUB_FULL) already exists on GitHub ($$INFO), and this checkout has no origin."; \
		echo "       If it holds this project, add it (make github-remote-ssh) and run make github-push."; \
		echo "       If it holds something else, rename or archive it on GitHub first, then run this again."; \
		exit 1; \
	else \
		gh repo create "$(GITHUB_FULL)" --$(GITHUB_VISIBILITY) --source=. --remote=origin --push; \
	fi

# Makes an existing repository public. Refuses while GitHub holds anything that is not this
# checkout's history: a branch other than main, a tag this checkout lacks, or a main this
# checkout does not contain. Publishing cannot be undone (forks and clones keep the code).
github-public: github-check require-main require-origin ## Make the GitHub repository public (refuses if it holds history this checkout lacks)
	@$(STRICT); \
	VISIBILITY=$$(gh repo view "$(GITHUB_FULL)" --json visibility --jq .visibility); \
	if [ "$$VISIBILITY" = "PUBLIC" ]; then echo "$(GITHUB_FULL) is already public."; exit 0; fi; \
	REMOTE_MAIN=$$(git ls-remote --heads origin main | awk '{print $$1}'); \
	if [ -z "$$REMOTE_MAIN" ]; then echo "error: origin has no main yet. Run: make github-push"; exit 1; fi; \
	if ! git cat-file -e "$$REMOTE_MAIN^{commit}" 2>/dev/null || ! git merge-base --is-ancestor "$$REMOTE_MAIN" HEAD; then \
		echo "error: origin/main has commits this checkout does not contain. Run: make github-pull"; exit 1; \
	fi; \
	OTHER_BRANCHES=$$(git ls-remote --heads origin | awk '{print $$2}' | sed 's|^refs/heads/||' | grep -vx main || true); \
	OTHER_TAGS=$$(git ls-remote --tags --refs origin | while read -r _ ref; do \
		git show-ref --verify --quiet "$$ref" || echo "$${ref#refs/tags/}"; done); \
	if [ -n "$$OTHER_BRANCHES$$OTHER_TAGS" ]; then \
		echo "error: $(GITHUB_FULL) holds history this checkout lacks; making it public would publish it."; \
		if [ -n "$$OTHER_BRANCHES" ]; then echo "  branches:"; echo "$$OTHER_BRANCHES" | sed 's/^/    /'; fi; \
		if [ -n "$$OTHER_TAGS" ]; then echo "  tags (and their releases):"; echo "$$OTHER_TAGS" | sed 's/^/    /'; fi; \
		echo "  Delete them on GitHub or move them to another repository, then run this again."; \
		exit 1; \
	fi; \
	gh repo edit "$(GITHUB_FULL)" --visibility public --accept-visibility-change-consequences; \
	echo "$(GITHUB_FULL) is now public."

github-remote-ssh: require-repo ## Add origin over SSH by hand (only if origin is missing)
	@if git remote get-url origin >/dev/null 2>&1; then \
		echo "error: origin is already set:"; git remote -v; exit 1; \
	fi
	git remote add origin "$(GIT_REMOTE_SSH)"
	@echo "Added origin $(GIT_REMOTE_SSH). Next: make github-push"

github-verify: require-repo ## Show remotes and branches; fail if any branch but main exists
	@echo "=== remotes ==="; git remote -v
	@echo "=== branches ==="; git branch -a
	@if git remote get-url origin >/dev/null 2>&1; then git fetch --prune origin; fi
	@EXTRA=$$(git for-each-ref --format='%(refname:short)' refs/heads refs/remotes \
		| grep -v -e '^main$$' -e '^origin/main$$' -e '^origin/HEAD$$' -e '^origin$$' || true); \
	if [ -n "$$EXTRA" ]; then \
		echo "error: main is the only branch, but these exist:"; echo "$$EXTRA" | sed 's/^/  /'; \
		exit 1; \
	fi
	@echo "main is the only branch."

# Brings origin/main into the local main.
# - Same commit, or local commits ahead: nothing to do.
# - GitHub is ahead: fast-forward.
# - Both have commits the other lacks: a normal merge. Never a rebase, never a reset.
# - The worktree must be clean before anything is changed.
github-pull: require-main require-origin ## Bring origin/main into main (fast-forward, else a normal merge)
	@$(STRICT); \
	git fetch origin main 2>/dev/null || { echo "origin has no main yet; nothing to pull."; exit 0; }; \
	LOCAL=$$(git rev-parse --verify --quiet HEAD || true); \
	REMOTE=$$(git rev-parse --verify --quiet refs/remotes/origin/main || true); \
	if [ -z "$$REMOTE" ]; then \
		echo "origin has no main yet; nothing to pull."; \
	elif [ "$$LOCAL" = "$$REMOTE" ]; then \
		echo "Already up to date ($$LOCAL)."; \
	elif [ -n "$$LOCAL" ] && git merge-base --is-ancestor "$$REMOTE" "$$LOCAL"; then \
		echo "main already contains origin/main; nothing to pull."; \
	elif [ -n "$$(git status --porcelain)" ]; then \
		echo "error: origin/main has new commits, but the worktree is not clean. Commit first (make github-push does both)."; \
		exit 1; \
	elif [ -z "$$LOCAL" ] || git merge-base --is-ancestor "$$LOCAL" "$$REMOTE"; then \
		git merge --ff-only refs/remotes/origin/main; \
		echo "Fast-forwarded main to $$REMOTE."; \
	else \
		git merge --no-edit refs/remotes/origin/main; \
		echo "Merged origin/main into main. Test what the merge touched before pushing."; \
	fi

# Commits everything that changed, and pushes main.
# - Refuses on any branch but main, and without a Conventional Commits subject when there is
#   something to commit.
# - Runs no checks of its own. The pre-commit hook formats, lints and looks for secrets.
# - A rejected push is integrated with a fast-forward or a normal merge and pushed again. It
#   is never forced.
github-push: github-check require-main require-origin ## Commit and push main: GITHUB_COMMIT_MSG='<type>: <what changed>'
	@if [ -n "$$(git status --porcelain)" ]; then \
		SUBJECT=$$(printf '%s\n' "$$GITHUB_COMMIT_MSG" | head -n 1); \
		if [ -z "$$SUBJECT" ]; then \
			echo "error: there are changes to commit. Usage: make github-push GITHUB_COMMIT_MSG='<type>: <what changed>'"; \
			exit 1; \
		fi; \
		if ! printf '%s\n' "$$SUBJECT" | grep -Eq '$(COMMIT_PATTERN)'; then \
			echo "error: '$$SUBJECT' is not a Conventional Commits subject: <type>(<optional scope>): <what changed>"; \
			echo "       types: $(subst |, ,$(COMMIT_TYPES))"; \
			exit 1; \
		fi; \
		if [ "$${#SUBJECT}" -gt 72 ]; then \
			echo "error: the commit subject has $${#SUBJECT} characters; keep it to 72 or fewer"; \
			exit 1; \
		fi; \
	fi
	@$(STRICT); \
	if [ -n "$$(git status --porcelain)" ]; then \
		git add -A; \
		$(GUARD_STAGED_SECRETS); \
		git commit -m "$$GITHUB_COMMIT_MSG"; \
	else \
		echo "Nothing to commit."; \
	fi
	@$(STRICT); \
	if git push -u origin main; then \
		exit 0; \
	fi; \
	echo "Push rejected. Integrating origin/main (fast-forward or a normal merge)."; \
	git fetch origin main; \
	if git merge-base --is-ancestor HEAD refs/remotes/origin/main; then \
		git merge --ff-only refs/remotes/origin/main; \
	else \
		git merge --no-edit refs/remotes/origin/main; \
	fi; \
	git push -u origin main

# Sequential on purpose (safe with make -j): init, main, hooks, first commit, create on
# GitHub, verify.
github-bootstrap: ## New machine or new repository: init, hooks, first commit, create on GitHub, verify
	@$(MAKE) --no-print-directory github-check
	@$(MAKE) --no-print-directory git-init
	@$(MAKE) --no-print-directory git-main
	@$(MAKE) --no-print-directory hooks
	@$(MAKE) --no-print-directory github-initial-commit
	@$(MAKE) --no-print-directory github-repo-create
	@$(MAKE) --no-print-directory github-verify
