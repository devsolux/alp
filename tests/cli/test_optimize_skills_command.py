"""Tests for alp optimize skills CLI command."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from alp.cli import cli


class TestOptimizeSkillsCommand:
    def test_help(self) -> None:
        result = CliRunner().invoke(cli, ["optimize", "skills", "--help"])
        assert result.exit_code == 0

    def test_dry_run_no_traces(self, tmp_path: Path) -> None:
        class _EmptyStore:
            def list_traces(self, *, limit: int = 100, **kwargs):
                return []

        with patch(
            "alp.cli.optimize_cmd._get_trace_store",
            return_value=_EmptyStore(),
        ):
            result = CliRunner().invoke(cli, ["optimize", "skills", "--dry-run"])
            assert result.exit_code == 0

    def test_optimize_runs_with_mocked_optimizer(self, tmp_path: Path) -> None:
        from alp.core.types import StepType, Trace, TraceStep
        from alp.learning.agents.skill_optimizer import (
            SkillOptimizationResult,
        )

        def _trace(skill_name="research-skill"):
            return Trace(
                query=f"q for {skill_name}",
                steps=[
                    TraceStep(
                        step_type=StepType.TOOL_CALL,
                        timestamp=0.0,
                        input={"tool": f"skill_{skill_name}", "arguments": {}},
                        output={"success": True, "result": "ok"},
                        metadata={
                            "skill": skill_name,
                            "skill_kind": "instructional",
                        },
                    ),
                ],
                outcome="success",
                feedback=1.0,
                result="ok",
            )

        class _Store:
            def list_traces(self, *, limit: int = 100, **kwargs):
                return [_trace() for _ in range(25)]

        fake_results = {
            "research-skill": SkillOptimizationResult(
                skill_name="research-skill",
                status="optimized",
                trace_count=25,
                overlay_path=tmp_path / "research-skill" / "optimized.toml",
            ),
        }

        with patch(
            "alp.cli.optimize_cmd._get_trace_store",
            return_value=_Store(),
        ):
            with patch(
                "alp.learning.agents.skill_optimizer.SkillOptimizer.optimize",
                return_value=fake_results,
            ):
                result = CliRunner().invoke(
                    cli, ["optimize", "skills", "--policy", "dspy"]
                )
                assert result.exit_code == 0
                assert "research-skill" in result.output
                assert "optimized" in result.output


def _skill_trace(skill_name: str):
    from alp.core.types import StepType, Trace, TraceStep

    return Trace(
        query=f"q for {skill_name}",
        steps=[
            TraceStep(
                step_type=StepType.TOOL_CALL,
                timestamp=0.0,
                input={"tool": f"skill_{skill_name}", "arguments": {}},
                output={"success": True, "result": "ok"},
                metadata={"skill": skill_name, "skill_kind": "instructional"},
            ),
        ],
        outcome="success",
        feedback=1.0,
        result="ok",
    )


class _TraceStore:
    def __init__(self, *names: str, count: int = 3) -> None:
        self._traces = [_skill_trace(name) for name in names for _ in range(count)]

    def list_traces(self, *, limit: int = 100, **kwargs):
        return list(self._traces[:limit])


class TestOptimizeSkillsSeesInstalledPackages:
    """Regression: the command built an empty SkillManager, so which skills
    it optimized came from trace metadata alone. It now optimizes the
    installed packages and skips every other traced name."""

    @pytest.fixture
    def home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        from alp.core.config import load_config
        from alp.skills.packages import SkillPackageService

        monkeypatch.setenv("ALP_HOME", str(tmp_path))
        load_config.cache_clear()
        service = SkillPackageService.from_config(load_config())
        assert service.create_local("research-skill", "Research", "Body").ok
        return tmp_path

    def test_run_optimizes_installed_packages_only(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from alp.learning.agents.skill_optimizer import (
            SkillOptimizer,
            _OptimizerOutput,
        )

        optimized: list[str] = []

        def fake_run(self, skill_name, skill_traces):
            optimized.append(skill_name)
            return _OptimizerOutput(description="Optimized description")

        monkeypatch.setattr(SkillOptimizer, "_run_dspy", fake_run)
        store = _TraceStore("research-skill", "ghost-skill")
        with patch("alp.cli.optimize_cmd._get_trace_store", return_value=store):
            result = CliRunner().invoke(
                cli, ["optimize", "skills", "--min-traces", "2"]
            )

        assert result.exit_code == 0, result.output
        assert optimized == ["research-skill"]
        overlays = home / "learning" / "skills"
        assert (overlays / "research-skill" / "optimized.toml").is_file()
        assert not (overlays / "ghost-skill").exists()
        assert "not_installed" in result.output

    def test_dry_run_marks_skills_that_are_not_installed(self, home: Path) -> None:
        store = _TraceStore("research-skill", "ghost-skill")
        with patch("alp.cli.optimize_cmd._get_trace_store", return_value=store):
            result = CliRunner().invoke(
                cli, ["optimize", "skills", "--dry-run", "--min-traces", "2"]
            )

        assert result.exit_code == 0, result.output
        lines = {
            line.split("│")[1].strip(): line
            for line in result.output.splitlines()
            if line.count("│") >= 3
        }
        assert "would optimize" in lines["research-skill"]
        assert "skip (not installed)" in lines["ghost-skill"]
