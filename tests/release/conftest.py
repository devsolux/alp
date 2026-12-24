"""Shared parts of the release tests: the scripts, the workflow, and stand-ins.

Nothing here reaches GitHub, Apple, Azure or Sigstore. Programs that would are replaced
by small stand-ins on PATH, which write each call into a log.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts/release"
# The scripts import each other by name, as they do when they run.
sys.path.insert(0, str(SCRIPTS))

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}


class Sandbox:
    """A folder with stand-ins on PATH and the log of their calls."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.tools = folder / "tools"
        self.tools.mkdir()
        self.log = folder / "calls.log"
        self.log.touch()
        self.temp = folder / "temp"
        self.temp.mkdir()
        self.env = {
            "PATH": f"{self.tools}{os.pathsep}{os.environ['PATH']}",
            "HOME": os.environ["HOME"],
            "LOG": str(self.log),
            "RUNNER_TEMP": str(self.temp),
            "GITHUB_OUTPUT": str(folder / "output"),
            "GITHUB_STEP_SUMMARY": str(folder / "summary"),
            "GITHUB_REPOSITORY": "devsolux/alp",
            **GIT_IDENTITY,
        }
        # A retry waits for nothing here.
        self.tool("sleep", 'echo "sleep $*" >> "$LOG"')

    def tool(
        self, name: str, script: str, shebang: str = "#!/usr/bin/env bash"
    ) -> None:
        file = self.tools / name
        file.write_text(f"{shebang}\n{script}\n", encoding="utf-8")
        file.chmod(0o755)

    def run(
        self, command: list[str], cwd: Path | None = None, **env: str
    ) -> subprocess.CompletedProcess[str]:
        """Only the environment given here: no secret of the machine gets in."""
        return subprocess.run(
            command,
            cwd=cwd or self.folder,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def step(
        self, script: str, cwd: Path | None = None, **env: str
    ) -> subprocess.CompletedProcess[str]:
        """Runs the script of a workflow step the way GitHub does."""
        shell = ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c"]
        return self.run([*shell, script], cwd, **env)

    @property
    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()

    @property
    def outputs(self) -> dict[str, str]:
        file = Path(self.env["GITHUB_OUTPUT"])
        lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
        return dict(line.split("=", 1) for line in lines)

    @property
    def summary(self) -> str:
        file = Path(self.env["GITHUB_STEP_SUMMARY"])
        return file.read_text(encoding="utf-8") if file.exists() else ""


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    folder = tmp_path / "sandbox"
    folder.mkdir()
    return Sandbox(folder)


@pytest.fixture(scope="session")
def workflows() -> dict[str, dict]:
    """Every workflow by file name. YAML 1.1 reads the key ``on`` as True."""
    return {
        file.name: yaml.safe_load(file.read_text(encoding="utf-8"))
        for file in sorted((ROOT / ".github/workflows").glob("*.y*ml"))
    }


@pytest.fixture(scope="session")
def jobs(workflows: dict[str, dict]) -> dict[str, dict]:
    return workflows["release.yml"]["jobs"]


@pytest.fixture(scope="session")
def step(jobs: dict[str, dict]) -> Callable[[str, str], dict]:
    def find(job: str, name: str) -> dict:
        return next(s for s in jobs[job]["steps"] if s.get("name") == name)

    return find
