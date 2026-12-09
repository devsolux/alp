# ALP · the local pipeline and the git and GitHub helpers. Day-to-day commands (setup, run,
# test one thing) are in ./dev.sh; AGENTS.md lists both.
#
# Local-first CI: everything a push or a pull request used to start on GitHub runs here.
# GitHub Actions only builds and publishes releases (v* and desktop-v* tags, or a manual
# dispatch). The pre-push hook runs `make ci` (.pre-commit-config.yaml).
#
#   make ci         lint + tests + Rust + frontend + installer bats + docs build
#   make security   secrets (gitleaks), filesystem vulns (trivy), SAST (bandit, semgrep)
#   make audit      lockfile advisories (OSV for uv.lock, cargo-deny, npm audit)
#   make check      ci, then security: what github-push runs before it commits
#   make ci-full    ci + desktop crate + Python 3.14 + Docker image + installer matrix
#
#   make github-bootstrap                               new machine or new repository
#   make github-push GITHUB_COMMIT_MSG='feat: <what>'   check, commit and push main
#   make github-release                                 tag v<version>: PyPI, docs, desktop edge
#   make github-release-desktop                         tag desktop-v<version>: stable desktop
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

BANDIT_VERSION     := 1.9.4
CARGO_DENY_VERSION := 0.21.0
NPM_VERSION        := 11.21.3
TRIVY_SKIP_DIRS    := .venv,.venv-py314,.pytest_cache,frontend/node_modules,rust/target,frontend/src-tauri/target,examples/cross_device_travel/target,site,.ci-reports,.claude/worktrees

IMAGE    ?= alp-validation:local
PLATFORM ?=

# ── GitHub ───────────────────────────────────────────────────────────────────────────────────
GITHUB_ORG  ?= devsolux
GITHUB_REPO ?= alp
GITHUB_FULL ?= $(GITHUB_ORG)/$(GITHUB_REPO)
# Public: GitHub Pages (the docs and install.sh), the release downloads the installers use and
# the desktop app's update channel are only reachable in a public repository.
GITHUB_VISIBILITY ?= public
# Used by github-remote-ssh, when origin is added by hand instead of by `gh repo create`.
GIT_REMOTE_SSH ?= git@github.com:$(GITHUB_FULL).git

# Commit subject for github-push, in Conventional Commits form (CONTRIBUTING.md):
# `<type>(<optional scope>): <what changed>`, at most 72 characters.
GITHUB_COMMIT_MSG ?=
export GITHUB_COMMIT_MSG
COMMIT_TYPES   := feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert
COMMIT_PATTERN := ^($(COMMIT_TYPES))(\([a-z0-9._/-]+\))?!?: [^ ]

# What `check` and `github-push` run. Both must pass before anything is committed or pushed.
CHECKS ?= $(MAKE) --no-print-directory ci && $(MAKE) --no-print-directory security
CHECKS_PASSED ?= make ci, make security
RUN_CHECKS = if ! ( $(CHECKS) ); then echo "error: the checks failed; nothing was committed or pushed"; exit 1; fi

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
        check ci lint workflows versions test test-py314 rust frontend bash-test docs docs-wiki desktop-check \
        security secrets trivy trivy-image bandit semgrep \
        audit audit-python audit-rust audit-npm \
        ci-full docker-validate docker-validate-gpu installer-matrix \
        act dev-tag clone-stats launchd-install launchd-uninstall clean-reports \
        git-check github-check github-auth git-init git-main require-repo require-main \
        require-origin require-clean github-initial-commit github-repo-create github-remote-ssh \
        github-public github-verify github-pull github-push github-bootstrap \
        github-release-dry-run github-secrets-check github-release github-release-desktop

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

format: ## Auto-format Python sources
	uv run --extra dev ruff format src/ tests/

hooks: ## Install the pre-commit and pre-push git hooks (pre-commit from the dev extra)
	@if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then \
	  uv run --extra dev pre-commit install --install-hooks; \
	else \
	  echo "hooks: not a git checkout; skipping (make github-bootstrap installs them)"; \
	fi

# ------------------------------------------------------------------- ci ----

check: ## Every check a commit needs: make ci, then make security
	@$(STRICT); $(RUN_CHECKS)

# Records the tree that passed (scripts/ci/tree-mark.sh), so the pre-push hook skips a second
# run for a commit of exactly that tree.
ci: ## Full local CI (replaces PR/push checks)
	@$(STRICT); \
	tree="$$(scripts/ci/tree-mark.sh tree)"; \
	$(MAKE) --no-print-directory lint test rust frontend bash-test docs; \
	scripts/ci/tree-mark.sh mark "$$tree"; \
	echo "make ci: all checks passed"

lint: workflows versions ## Ruff lint + format check, workflow policy, manifest versions
	uv run --extra dev ruff check src/ tests/
	uv run --extra dev ruff format --check src/ tests/

workflows: ## Release-only trigger policy, actionlint, zizmor
	uv run --no-project --with 'pyyaml>=6,<7' python scripts/ci/check-workflow-triggers.py
	actionlint -shellcheck="$$(command -v shellcheck || true)" .github/workflows/*.yml
	zizmor --offline --persona=regular --no-progress .github/workflows/

versions: ## Every hand-written version field (Python, Rust, desktop, web) names the same release
	@$(PY_TOOL) scripts/ci/check-versions.py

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
	cargo fmt --manifest-path examples/cross_device_travel/Cargo.toml --check
	cargo clippy --locked --manifest-path examples/cross_device_travel/Cargo.toml --all-targets -- -D warnings
	cargo test --locked --manifest-path examples/cross_device_travel/Cargo.toml

frontend: ## Frontend install, tests, type-check and build
	@v=$$(npm --version); [ "$$v" = "$(NPM_VERSION)" ] || \
	  echo "warning: npm $$v differs from the reviewed npm $(NPM_VERSION) (frontend/package.json packageManager)"
	cd frontend && npm ci
	cd frontend && node --test scripts/check-audit.node-test.mjs
	cd frontend && npm test
	cd frontend && npx tsc --noEmit
	cd frontend && npm run build

bash-test: ## Installer bats tests (in Docker by default; BATS_MODE=local to use host bats)
	PLATFORM=$(PLATFORM) scripts/ci/bats.sh

docs: ## Build the MkDocs site
	uv run --extra docs mkdocs build

docs-wiki: ## Export GitHub Wiki pages to dist/alp-wiki.zip
	$(PY_TOOL) scripts/export_wiki.py dist/alp-wiki.zip

desktop-check: ## Tauri desktop crate: type-check and cargo test (native macOS)
	cd frontend && npm ci && npx tsc --noEmit
	@mkdir -p frontend/dist; [ -f frontend/dist/index.html ] || echo '<html><body></body></html>' > frontend/dist/index.html
	cd frontend/src-tauri && cargo test

# ------------------------------------------------------------- security ----

security: secrets trivy bandit semgrep ## Secrets, filesystem vulns and SAST
	@echo "make security: all checks passed"

secrets: ## gitleaks secret scan (git history, or working tree outside git)
	scripts/ci/gitleaks.sh

trivy: $(REPORTS) ## trivy fs: HIGH/CRITICAL fixable vulns and secrets
	$(PY_TOOL) scripts/ci/trivy-ignore.py > $(REPORTS)/trivyignore.yaml
	trivy fs --quiet --scanners vuln,secret --severity HIGH,CRITICAL --ignore-unfixed \
	  --ignorefile $(REPORTS)/trivyignore.yaml --skip-dirs $(TRIVY_SKIP_DIRS) --exit-code 1 .

trivy-image: $(REPORTS) ## trivy image scan of IMAGE (default: the docker-validate image)
	$(PY_TOOL) scripts/ci/trivy-ignore.py > $(REPORTS)/trivyignore.yaml
	trivy image --quiet --severity HIGH,CRITICAL --ignore-unfixed \
	  --ignorefile $(REPORTS)/trivyignore.yaml --exit-code 1 $(IMAGE)

bandit: ## Bandit: reject HIGH severity + HIGH confidence findings
	uvx --python 3.13 bandit==$(BANDIT_VERSION) -r src/alp -lll -iii -f screen

semgrep: $(REPORTS) ## Semgrep (pinned image); new findings vs origin/main, or full scan
	scripts/ci/semgrep.sh $(REPORTS)/semgrep.json

# ---------------------------------------------------------------- audit ----

audit: audit-python audit-rust audit-npm ## Lockfile advisory audits (fail closed)
	@echo "make audit: all checks passed"

audit-python: $(REPORTS) ## OSV advisories for every package in uv.lock
	$(PY_TOOL) scripts/security/audit_dependencies.py python \
	  --lockfile uv.lock --output $(REPORTS)/python-lock-audit.json

audit-rust: $(REPORTS) ## cargo-deny advisories + sources for both Cargo.lock files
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
	@set -euo pipefail; status=0; \
	(cd frontend && npm audit --json) > $(REPORTS)/npm-audit.json || status=$$?; \
	if [ $$status -gt 1 ]; then echo "npm audit failed to run (exit $$status)"; exit $$status; fi; \
	node frontend/scripts/check-audit.mjs $(REPORTS)/npm-audit.json

# ------------------------------------------------------- heavier checks ----

ci-full: ci desktop-check test-py314 docker-validate trivy-image installer-matrix ## Everything, incl. Docker and 3.14
	@echo "make ci-full: all checks passed"

docker-validate: ## Build the CPU image and smoke-test it (PLATFORM=linux/amd64 to emulate x86_64)
	IMAGE=$(IMAGE) PLATFORM=$(PLATFORM) scripts/ci/docker-validate.sh deploy/docker/Dockerfile cpu

docker-validate-gpu: ## Build both GPU images (no GPU needed; defaults to linux/amd64)
	IMAGE=alp-validation:nvidia PLATFORM=$(or $(PLATFORM),linux/amd64) scripts/ci/docker-validate.sh deploy/docker/Dockerfile.gpu gpu
	IMAGE=alp-validation:rocm PLATFORM=$(or $(PLATFORM),linux/amd64) scripts/ci/docker-validate.sh deploy/docker/Dockerfile.gpu.rocm gpu

installer-matrix: ## Run install.sh end-to-end in Ubuntu 22.04/24.04 and Fedora 40 containers
	PLATFORM=$(PLATFORM) scripts/ci/installer-matrix.sh

# -------------------------------------------------------------- release ----

WORKFLOW ?= .github/workflows/pypi-publish.yml
EVENT    ?= workflow_dispatch
ACT_FLAGS ?= --dryrun
ACT_IMAGE ?= catthehacker/ubuntu:act-latest
act: ## Simulate a release workflow with act (dry run unless ACT_FLAGS=)
	act $(EVENT) -W $(WORKFLOW) --container-architecture linux/amd64 \
	  -P ubuntu-latest=$(ACT_IMAGE) -P ubuntu-24.04=$(ACT_IMAGE) $(ACT_FLAGS)

dev-tag: ## Create the next vX.Y.Z.devN tag at HEAD (PUSH=1 pushes it and starts releases)
	PUSH=$(PUSH) scripts/ci/dev-tag.sh

# ------------------------------------------------------------ scheduled ----

clone-stats: ## Fetch GitHub clone traffic into .github/clone-stats/ (needs gh auth)
	$(PY_TOOL) scripts/ci/clone-stats.py

LAUNCHD_LABEL := com.devsolux.alp.ci-audit
LAUNCHD_PLIST := $(HOME)/Library/LaunchAgents/$(LAUNCHD_LABEL).plist
launchd-install: ## Schedule a weekly local audit + security run (macOS launchd)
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

require-clean: require-repo
	@[ -z "$$(git status --porcelain)" ] || { echo "error: the worktree is not clean; commit first (make github-push)"; exit 1; }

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
		echo "Merged origin/main into main. Run the checks before pushing."; \
	fi

# Runs every check, commits everything that changed, and pushes main.
# - Refuses on any branch but main, and without a Conventional Commits subject when there is
#   something to commit.
# - The hooks run (ruff, staged secrets, workflow policy; make ci and trivy on push). The
#   pre-push hook skips its make ci when this tree has just passed it (scripts/ci/tree-mark.sh).
# - A rejected push is integrated with a fast-forward or a normal merge, checked again and
#   pushed again. It is never forced.
github-push: github-check require-main require-origin ## Check, commit and push main: GITHUB_COMMIT_MSG='<type>: <what changed>'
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
	@$(STRICT); $(RUN_CHECKS)
	@$(STRICT); \
	if [ -n "$$(git status --porcelain)" ]; then \
		git add -A; \
		$(GUARD_STAGED_SECRETS); \
		git commit -m "$$GITHUB_COMMIT_MSG" -m "Checks passed: $(CHECKS_PASSED)"; \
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
	$(RUN_CHECKS); \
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

# The PyPI workflow started by hand with dry_run: it builds the web UI and the wheel and
# validates them; the only upload is to TestPyPI, and only when a TEST_PYPI_API_TOKEN secret
# exists. It uses Actions minutes, so it runs before a release tag, not after every push.
github-release-dry-run: github-check require-main require-origin ## Build and validate the package on GitHub for the pushed main, without a PyPI upload
	@$(STRICT); \
	git fetch --quiet origin main; \
	if [ "$$(git rev-parse HEAD)" != "$$(git rev-parse refs/remotes/origin/main)" ]; then \
		echo "error: main and origin/main differ; the dry run would not build this commit. Run: make github-push"; \
		exit 1; \
	fi; \
	gh workflow run pypi-publish.yml --repo "$(GITHUB_FULL)" --ref main -f dry_run=true; \
	echo "Started the release dry run for $$(git rev-parse --short HEAD). Watch it with: gh run watch --repo $(GITHUB_FULL)"

# Repository secrets cannot be read back. release-secrets.yml signs a sample with the updater key
# and checks it against the app's public key, and logs in to Apple's notary service, so a changed
# secret is confirmed before a release tag. It builds and publishes nothing.
github-secrets-check: github-check require-main require-origin ## Check the release secrets on GitHub (updater key, Apple ID) without building
	@$(STRICT); \
	git fetch --quiet origin main; \
	if [ "$$(git rev-parse HEAD)" != "$$(git rev-parse refs/remotes/origin/main)" ]; then \
		echo "error: main and origin/main differ; the check would run another commit's public key. Run: make github-push"; \
		exit 1; \
	fi; \
	gh workflow run release-secrets.yml --repo "$(GITHUB_FULL)" --ref main; \
	echo "Started the release secrets check. Watch it with: gh run watch --repo $(GITHUB_FULL)"

# Tags the pushed main with <prefix><version>, the version from the manifests (make versions),
# and pushes the tag. Refuses unless main is clean and equal to origin/main, and never moves or
# replaces an existing tag. $(call push_release_tag,<prefix>,<label>)
push_release_tag = \
	VERSION="$$($(PY_TOOL) scripts/ci/check-versions.py --print)"; \
	TAG="$(1)$$VERSION"; \
	git fetch --quiet --tags origin main 2>/dev/null || { echo "error: origin has no main yet. Run: make github-push"; exit 1; }; \
	if [ "$$(git rev-parse HEAD)" != "$$(git rev-parse refs/remotes/origin/main)" ]; then \
		echo "error: main and origin/main differ; the release must be the pushed commit. Run: make github-push"; \
		exit 1; \
	fi; \
	if git rev-parse --verify --quiet "refs/tags/$$TAG" >/dev/null; then \
		echo "error: $$TAG already exists; a release tag is never moved. Raise the version in every manifest first (make versions)."; \
		exit 1; \
	fi; \
	git tag -a "$$TAG" -m "$(2) $$VERSION"; \
	git push origin "refs/tags/$$TAG"; \
	echo "Pushed $$TAG. Follow the release workflows with: gh run list --repo $(GITHUB_FULL) --limit 5"

# v<version>: publishes to PyPI, deploys the docs site (and install.sh) to GitHub Pages, and
# builds the desktop installers into the desktop-edge pre-release.
github-release: github-check require-main require-origin require-clean ## Tag the pushed main as v<version>: PyPI, docs site, desktop edge build
	@$(STRICT); $(call push_release_tag,v,ALP)

# desktop-v<version>: the stable desktop release, the only kind installed apps update to. The
# workflow builds it as a draft, verifies every platform's signed update, publishes it and points
# the desktop-latest update channel at it.
github-release-desktop: github-check require-main require-origin require-clean ## Tag the pushed main as desktop-v<version>: the stable release installed apps update to
	@$(STRICT); $(call push_release_tag,desktop-v,ALP Desktop)
