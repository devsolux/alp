"""Cached skill installation survives failed upstream refreshes."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from alp.cli import cli
from alp.core.config import ALPConfig
from alp.skills.sources.github import GitHubResolver
from alp.skills.sources.hermes import HermesResolver
from alp.skills.sources.openclaw import OpenClawResolver


@pytest.fixture(params=["hermes", "openclaw", "github"])
def resolver(request, tmp_path):
    root = tmp_path / "cache"
    kind = request.param
    if kind == "github":
        return GitHubResolver(root, "https://example.invalid/skills.git")
    return {"hermes": HermesResolver, "openclaw": OpenClawResolver}[kind](root)


def cached_skill(resolver):
    root = resolver.cache_dir()
    folder = root / "skills" / "research" / "cached"
    folder.mkdir(parents=True)
    (root / ".git").mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: cached\ndescription: A cached skill\n---\nRead these instructions."
    )
    return folder


def failed_pull(command, **kwargs):
    if "pull" in command:
        raise subprocess.CalledProcessError(1, command, stderr="network unavailable")
    if "rev-parse" in command:
        return subprocess.CompletedProcess(command, 0, stdout="cached-commit\n")
    raise AssertionError(f"Unexpected command: {command}")


def test_usable_cache_survives_refresh_failure(resolver):
    folder = cached_skill(resolver)
    with patch("subprocess.run", side_effect=failed_pull):
        resolver.sync()
        found = resolver.list_skills()
    assert len(found) == 1
    assert found[0].path == folder
    assert found[0].commit == "cached-commit"
    assert "may be stale" in resolver.refresh_warning


def hanging_git(command, *, timeout=None, **kwargs):
    """A clone or pull that runs until its time limit."""
    if "rev-parse" in command:
        return subprocess.CompletedProcess(command, 0, stdout="cached-commit\n")
    assert timeout, "this git would never end"
    if "clone" in command:
        (Path(command[-1]) / ".git").mkdir(parents=True)
    raise subprocess.TimeoutExpired(command, timeout)


def test_a_hanging_pull_uses_the_cache(resolver):
    cached_skill(resolver)
    with patch("subprocess.run", side_effect=hanging_git):
        resolver.sync()
    assert "may be stale" in resolver.refresh_warning


def test_a_hanging_clone_fails_and_leaves_no_cache(resolver):
    with patch("subprocess.run", side_effect=hanging_git):
        with pytest.raises(subprocess.TimeoutExpired):
            resolver.sync()
    assert not resolver.cache_dir().exists()


def test_initial_clone_failure_is_fatal(resolver):
    with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "git")):
        with pytest.raises(subprocess.CalledProcessError):
            resolver.sync()
    assert not resolver.refresh_warning


def test_empty_cache_does_not_hide_refresh_failure(resolver):
    (resolver.cache_dir() / ".git").mkdir(parents=True)
    with patch("subprocess.run", side_effect=failed_pull):
        with pytest.raises(subprocess.CalledProcessError):
            resolver.sync()
    assert not resolver.refresh_warning


def test_successful_refresh_clears_stale_warning(resolver):
    cached_skill(resolver)
    resolver.refresh_warning = "stale warning"
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
        resolver.sync()
    assert resolver.refresh_warning == ""


def service_for(resolver, tmp_path):
    """A package service whose only source is *resolver*."""
    from alp.skills.packages import SkillPackageService

    entry = {"source": resolver.name}
    if resolver.name == "github":
        entry["url"] = "https://example.invalid/skills.git"
    service = SkillPackageService(
        skills_dir=tmp_path / "installed",
        workspace_dir=None,
        sources=[entry],
        cache_dir=tmp_path / "cache",
        resolver_factory=lambda *_args: resolver,
    )
    return service, service.source_ids[0]


def test_install_uses_cached_skill_and_displays_warning(resolver, tmp_path):
    cached_skill(resolver)
    service, source_id = service_for(resolver, tmp_path)
    with (
        patch("subprocess.run", side_effect=failed_pull),
        patch("alp.cli.skill_cmd._get_service", return_value=service),
        patch("alp.cli.skill_cmd.load_config", return_value=ALPConfig()),
    ):
        result = CliRunner().invoke(
            cli, ["skill", "install", "--refresh", f"{source_id}:cached"]
        )
    assert result.exit_code == 0, result.output
    assert "may be stale" in " ".join(result.output.split())
    assert "Installed:" in result.output
    assert (tmp_path / "installed" / source_id / "cached" / "SKILL.md").is_file()
    package = service.get(f"imported:{source_id}/cached")
    assert package.provenance["commit"] == "cached-commit"


def test_cache_cannot_satisfy_missing_skill(resolver, tmp_path):
    cached_skill(resolver)
    service, source_id = service_for(resolver, tmp_path)
    with (
        patch("subprocess.run", side_effect=failed_pull),
        patch("alp.cli.skill_cmd._get_service", return_value=service),
        patch("alp.cli.skill_cmd.load_config", return_value=ALPConfig()),
    ):
        result = CliRunner().invoke(
            cli, ["skill", "install", "--refresh", f"{source_id}:missing"]
        )
    assert result.exit_code != 0
    assert "No skill named 'missing'" in result.output


def test_refresh_does_not_claim_success(resolver, tmp_path):
    cached_skill(resolver)
    service, _ = service_for(resolver, tmp_path)
    with (
        patch("subprocess.run", side_effect=failed_pull),
        patch("alp.cli.skill_cmd._get_service", return_value=service),
        patch("alp.cli.skill_cmd.load_config", return_value=ALPConfig()),
    ):
        result = CliRunner().invoke(cli, ["skill", "refresh"])
    assert result.exit_code == 0
    assert "may be stale" in " ".join(result.output.split())
    assert "skills in the catalog" not in result.output
