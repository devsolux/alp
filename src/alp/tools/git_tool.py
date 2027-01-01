"""Git tools — version control operations via subprocess."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from typing import Any

from alp._rust_bridge import get_rust_module
from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

# Maximum output size (50 KB)
_MAX_OUTPUT_BYTES = 50 * 1024


def _truncate(text: str) -> str:
    """Truncate output to _MAX_OUTPUT_BYTES."""
    data = text.encode("utf-8", errors="replace")
    if len(data) > _MAX_OUTPUT_BYTES:
        kept = data[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore")
        text = kept + "\n... (output truncated)"
    return text


def _check_git() -> str | None:
    """Return an error message if git is not available, else None."""
    if shutil.which("git") is None:
        return "git binary not found on PATH."
    return None


# Command-line settings that stop a repository's own config from running
# programs: command-line config outranks the repository's, and
# ``safe.bareRepository`` is honoured only from protected config like this.
# Mirrors ``hardening_config`` in rust/crates/alp-tools/src/builtin/git_tools.rs.
_HARDENING_CONFIG = (
    "core.fsmonitor=false",
    f"core.hooksPath={os.devnull}",
    "diff.external=",
    "core.pager=cat",
    "safe.bareRepository=explicit",
    "gc.auto=0",
    "maintenance.auto=false",
    "protocol.allow=never",
)

# Options for subcommands that can diff: no external diff or textconv driver.
_NO_DRIVERS = ("--no-ext-diff", "--no-textconv")


def _git_command(args: list[str]) -> list[str]:
    command = ["git"]
    for setting in _HARDENING_CONFIG:
        command += ["-c", setting]
    return command + args


def _git_env() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"GIT_EXTERNAL_DIFF", "GIT_PAGER"}
    }
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
    )
    return env


def _is_program_key(key: str) -> bool:
    """True for a config key that names a program ``-c`` cannot switch off.

    The driver name is the repository's choice, so ``filter.<driver>.*``,
    ``diff.<driver>.command`` and ``gpg[.<format>].program`` (or
    ``...Command``) cannot be overridden on the command line.
    """
    parts = key.lower().split(".")
    if parts[0] == "filter":
        return len(parts) >= 2
    if parts[0] == "diff":
        return len(parts) >= 3 and parts[-1] == "command"
    if parts[0] == "gpg":
        return parts[-1].endswith(("program", "command"))
    return False


def _repository_program_key(listing: str) -> str | None:
    """The first program key set in local or worktree scope of a
    ``git config --list --show-scope -z`` listing (``scope\\0key\\nvalue\\0``).
    The user's own global config (git-lfs filters, say) is trusted."""
    fields = listing.split("\0")
    for scope, entry in zip(fields[0::2], fields[1::2], strict=False):
        key = entry.partition("\n")[0]
        if scope in ("local", "worktree") and _is_program_key(key):
            return key
    return None


def _capture_git(
    args: list[str], cwd: str, *, errors: str = "replace"
) -> subprocess.CompletedProcess[str]:
    """Run git with the hardening config. A diff quotes files in whatever
    encoding they have, so undecodable bytes must not raise."""
    return subprocess.run(
        _git_command(args),
        capture_output=True,
        encoding="utf-8",
        errors=errors,
        cwd=cwd,
        env=_git_env(),
        timeout=30,
    )


class _Refused(Exception):
    """git may not run here. The message is for the model."""


def _nested_repositories(cwd: str) -> list[str]:
    """Paths of the repositories that the index of the one at *cwd* records:
    submodules, and a folder with its own ``.git`` that was added once."""
    # ``:/`` is the whole repository, also when *cwd* is a folder inside it.
    # File names keep their exact bytes, because git opens exactly those.
    listing = _capture_git(
        ["ls-files", "--stage", "-z", "--", ":/"], cwd, errors="surrogateescape"
    )
    if listing.returncode != 0:
        raise _Refused(f"Could not read the git index: {listing.stderr.strip()}")
    paths = []
    for entry in listing.stdout.split("\0"):
        # ``mode object stage\tpath``; 160000 is a commit of another repository.
        details, _, path = entry.partition("\t")
        nested = os.path.join(cwd, path)
        if details.startswith("160000 ") and os.path.lexists(
            os.path.join(nested, ".git")
        ):
            paths.append(nested)
    return paths


def _refuse_repository_programs(cwd: str, *, nested: bool) -> None:
    """Raise :class:`_Refused` when the repository at *cwd* names a program in
    its config. With *nested*, the repositories inside it count as well."""
    waiting, seen = [cwd], set()
    while waiting:
        path = waiting.pop()
        # A crafted tree can lead back to itself through a link.
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        config = _capture_git(
            ["config", "--list", "--show-scope", "--includes", "-z"], path
        )
        owner = (
            "the repository"
            if path == cwd
            else f"the nested repository '{os.path.relpath(path, cwd)}'"
        )
        if config.returncode != 0:
            raise _Refused(
                f"Could not read {owner}'s git config: {config.stderr.strip()}"
            )
        program_key = _repository_program_key(config.stdout)
        if program_key:
            raise _Refused(
                f"Refusing to run git here: {owner}'s config sets "
                f"`{program_key}`, which runs a program. Remove it or run "
                "git yourself."
            )
        if nested:
            waiting += _nested_repositories(path)


def _run_git(
    tool_name: str,
    args: list[str],
    cwd: str = ".",
    *,
    enters_nested: bool = False,
) -> ToolResult:
    """Run a git subcommand without running anything the repository configures.

    Hooks, fsmonitor, the pager and external diffs are switched off on the
    command line, and a repository whose own config names a filter, diff or
    signing program is refused. The same hardening as the Rust tools.

    Parameters
    ----------
    tool_name:
        The tool name reported in the result (e.g. ``"git_status"``).
    args:
        The git subcommand and its arguments (e.g. ``["status", "--porcelain"]``).
    cwd:
        Working directory for the command.
    enters_nested:
        Set for a command that may run git inside the repositories below this
        one. No option or config keeps ``git add`` and ``git commit`` out of
        them, and their config names programs just as well.

    Returns
    -------
    ToolResult
        With ``success`` derived from return code and ``metadata``
        containing ``returncode``.
    """
    err = _check_git()
    if err:
        return ToolResult(
            tool_name=tool_name,
            content=err,
            success=False,
        )

    try:
        _refuse_repository_programs(cwd, nested=enters_nested)
        result = _capture_git(args, cwd)
    except _Refused as exc:
        return ToolResult(tool_name=tool_name, content=str(exc), success=False)
    except FileNotFoundError:
        return ToolResult(
            tool_name=tool_name,
            content="git binary not found.",
            success=False,
        )
    except NotADirectoryError as exc:
        return ToolResult(
            tool_name=tool_name,
            content=f"Invalid repository path: {exc}",
            success=False,
        )
    except subprocess.TimeoutExpired:
        return ToolResult(
            tool_name=tool_name,
            content="Command timed out after 30 seconds.",
            success=False,
        )

    output = result.stdout
    if result.stderr:
        output += ("\n" if output else "") + result.stderr
    output = _truncate(output)

    return ToolResult(
        tool_name=tool_name,
        content=output or "(no output)",
        success=result.returncode == 0,
        metadata={"returncode": result.returncode},
    )


# ---------------------------------------------------------------------------
# GitStatusTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("git_status")
class GitStatusTool(BaseTool):
    """Show the working tree status of a git repository."""

    tool_id = "git_status"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="git_status",
            description=(
                "Show the working tree status of a git repository."
                " Returns porcelain-format output."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": (
                            "Path to the git repository. Default: current directory."
                        ),
                    },
                },
                "required": [],
            },
            category="vcs",
            required_capabilities=["file:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        repo_path = params.get("repo_path", ".")
        try:
            _rust = get_rust_module()
            output = _rust.GitStatusTool().execute(repo_path)
            return ToolResult(
                tool_name="git_status",
                content=_truncate(output) or "(no output)",
                success=True,
                metadata={"returncode": 0},
            )
        except ImportError as exc:
            logger.debug("Rust git_status fallback to CLI: %s", exc)
        except Exception as exc:
            return ToolResult(
                tool_name="git_status",
                content=f"Git status error: {exc}",
                success=False,
            )

        return _run_git(
            "git_status",
            ["status", "--porcelain", "--ignore-submodules=all"],
            cwd=repo_path,
        )


# ---------------------------------------------------------------------------
# GitDiffTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("git_diff")
class GitDiffTool(BaseTool):
    """Show changes in the working tree or staging area."""

    tool_id = "git_diff"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="git_diff",
            description=(
                "Show changes in the working tree or staging area."
                " Use staged=true for staged changes."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": (
                            "Path to the git repository. Default: current directory."
                        ),
                    },
                    "staged": {
                        "type": "boolean",
                        "description": (
                            "Show staged changes instead of unstaged. Default: false."
                        ),
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "Specific file path to diff. Default: all files."
                        ),
                    },
                },
                "required": [],
            },
            category="vcs",
            required_capabilities=["file:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        repo_path = params.get("repo_path", ".")
        staged = params.get("staged", False)
        file_path = params.get("path")

        if not staged and not file_path:
            try:
                _rust = get_rust_module()
                output = _rust.GitDiffTool().execute(repo_path)
                return ToolResult(
                    tool_name="git_diff",
                    content=_truncate(output) or "(no output)",
                    success=True,
                    metadata={"returncode": 0},
                )
            except ImportError as exc:
                logger.debug("Rust git_diff fallback to CLI: %s", exc)
            except Exception as exc:
                return ToolResult(
                    tool_name="git_diff",
                    content=f"Git diff error: {exc}",
                    success=False,
                )

        cmd = ["diff", *_NO_DRIVERS, "--ignore-submodules=all"]
        if staged:
            cmd.append("--staged")
        if file_path:
            cmd.append("--")
            cmd.append(file_path)

        return _run_git("git_diff", cmd, cwd=repo_path)


# ---------------------------------------------------------------------------
# GitCommitTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("git_commit")
class GitCommitTool(BaseTool):
    """Stage files and create a git commit."""

    tool_id = "git_commit"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="git_commit",
            description=(
                "Stage files and create a git commit."
                " Optionally stage specific files before committing."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "Commit message.",
                    },
                    "repo_path": {
                        "type": "string",
                        "description": (
                            "Path to the git repository. Default: current directory."
                        ),
                    },
                    "files": {
                        "type": "string",
                        "description": (
                            "Comma-separated files to stage,"
                            ' or "." for all.'
                            " If omitted, commits already-staged files."
                        ),
                    },
                },
                "required": ["message"],
            },
            category="vcs",
            required_capabilities=["file:write"],
            requires_confirmation=True,
        )

    def execute(self, **params: Any) -> ToolResult:
        message = params.get("message", "")
        if not message:
            return ToolResult(
                tool_name="git_commit",
                content="No commit message provided.",
                success=False,
            )

        repo_path = params.get("repo_path", ".")
        files = params.get("files")

        # Stage files if specified
        if files:
            file_list = [f.strip() for f in files.split(",") if f.strip()]
            if not file_list:
                return ToolResult(
                    tool_name="git_commit",
                    content="Empty files list after parsing.",
                    success=False,
                )
            add_result = _run_git(
                "git_commit",
                ["add", "--", *file_list],
                cwd=repo_path,
                enters_nested=True,
            )
            if not add_result.success:
                return ToolResult(
                    tool_name="git_commit",
                    content=f"git add failed: {add_result.content}",
                    success=False,
                    metadata=add_result.metadata,
                )

        # Commit
        return _run_git(
            "git_commit",
            ["commit", "-m", message],
            cwd=repo_path,
            enters_nested=True,
        )


# ---------------------------------------------------------------------------
# GitLogTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("git_log")
class GitLogTool(BaseTool):
    """Show the commit history of a git repository."""

    tool_id = "git_log"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="git_log",
            description=(
                "Show recent commit history of a git repository."
                " Returns the last N commits."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": (
                            "Path to the git repository. Default: current directory."
                        ),
                    },
                    "count": {
                        "type": "integer",
                        "description": ("Number of commits to show. Default: 10."),
                    },
                    "oneline": {
                        "type": "boolean",
                        "description": ("Use --oneline format. Default: true."),
                    },
                },
                "required": [],
            },
            category="vcs",
            required_capabilities=["file:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        repo_path = params.get("repo_path", ".")
        count = params.get("count", 10)
        oneline = params.get("oneline", True)

        # ``count`` becomes the ``-<n>`` argument. Anything but a positive
        # integer would let the caller inject a git option such as
        # ``--output=<file>``, which overwrites an arbitrary file.
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            return ToolResult(
                tool_name="git_log",
                content="count must be a positive integer.",
                success=False,
            )

        # The Rust tool has no full format: it always prints one line a commit.
        if oneline:
            try:
                _rust = get_rust_module()
                output = _rust.GitLogTool().execute(repo_path, count)
                return ToolResult(
                    tool_name="git_log",
                    content=_truncate(output) or "(no output)",
                    success=True,
                    metadata={"returncode": 0},
                )
            except Exception as exc:
                logger.debug("Rust git_log fallback to CLI: %s", exc)

        cmd = ["log", "--no-show-signature", *_NO_DRIVERS, f"-{count}"]
        if oneline:
            cmd.append("--oneline")

        return _run_git("git_log", cmd, cwd=repo_path)


__all__ = ["GitStatusTool", "GitDiffTool", "GitCommitTool", "GitLogTool"]
