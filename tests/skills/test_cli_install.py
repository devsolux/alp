"""End-to-end ``alp skill install`` against a real resolver over a fake cache."""

from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from alp.cli import cli
from alp.skills.packages import SkillPackageService


def _build_fake_hermes_cache(cache_root: Path) -> None:
    """Build a minimal Hermes cache; no clone, no network."""
    skill = cache_root / "skills" / "research" / "research-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        textwrap.dedent("""\
            ---
            name: research-skill
            description: A research skill
            ---

            Use the Bash tool to fetch data, then Read the file.
        """)
    )
    (skill / "references").mkdir()
    (skill / "references" / "sources.md").write_text("Sources")


class TestCliInstallE2E:
    def test_install_hermes_skill_e2e(self, tmp_path: Path) -> None:
        from alp.skills.sources.hermes import HermesResolver

        cache = tmp_path / "cache" / "hermes"
        _build_fake_hermes_cache(cache)
        service = SkillPackageService(
            skills_dir=tmp_path / "skills",
            workspace_dir=None,
            sources=[{"source": "hermes"}],
            cache_dir=tmp_path / "cache",
        )
        with patch("alp.cli.skill_cmd._get_service", return_value=service):
            result = CliRunner().invoke(
                cli, ["skill", "install", "hermes:research-skill"]
            )

        assert result.exit_code == 0, result.output
        assert "Installed: imported:hermes/research-skill" in result.output
        assert isinstance(service._resolvers["hermes"], HermesResolver)

        installed = tmp_path / "skills" / "hermes" / "research-skill"
        body = (installed / "SKILL.md").read_text()
        assert "shell_exec" in body
        assert "file_read" in body
        assert (installed / "references" / "sources.md").read_text() == "Sources"
        assert (installed / ".source").is_file()
        package = service.get("imported:hermes/research-skill")
        assert package is not None and package.eligible
